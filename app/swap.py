"""Swap quotes: TON in, DUST credited to the in-app mining balance.

There is no AMM call here and no router transaction. A swap is priced by the
server, shown to the user, and then paid as a normal TON transfer to the
treasury. When that transfer verifies, the DUST goes into the user's balance.
On-chain DUST is never minted or moved by this code.

Why quotes are signed and short-lived:
  * the DUST amount must not be recomputable by the client, or a user could
    edit the price;
  * a quote older than DUSTFLOW_QUOTE_TTL_SECONDS is refused, so a payment made
    after a price move cannot buy DUST at the old price.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from uuid import uuid4

from config import payments as payment_config

NANOTON = 1_000_000_000
DUST_PRECISION = Decimal("0.000000001")


class QuoteError(ValueError):
    """Quote cannot be produced or is no longer valid."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason


def _canonical(quote: dict) -> str:
    return "|".join(
        str(quote[key])
        for key in (
            "quote_id",
            "user_id",
            "amount_nanoton",
            "amount_ton",
            "rate_ton_per_dust",
            "dust_out",
            "fee_bps",
            "expires_at",
        )
    )


def sign_quote(quote: dict) -> str:
    if not payment_config.QUOTE_SECRET:
        raise QuoteError(
            "quote_signing_unavailable",
            "DUSTFLOW_QUOTE_SECRET is not configured",
        )
    return hmac.new(
        payment_config.QUOTE_SECRET.encode(),
        _canonical(quote).encode(),
        hashlib.sha256,
    ).hexdigest()


def verify_quote_signature(quote: dict) -> bool:
    try:
        expected = sign_quote(quote)
    except QuoteError:
        return False
    return hmac.compare_digest(expected, str(quote.get("signature", "")))


def build_quote(
    user_id: int,
    amount_nanoton: int,
    price_ton_per_dust: float | str | Decimal,
    now: datetime | None = None,
) -> dict:
    """Price a TON -> DUST purchase. Pure function, no database, no network."""

    if amount_nanoton <= 0:
        raise QuoteError("invalid_amount", "amount must be positive")

    amount_ton = Decimal(amount_nanoton) / Decimal(NANOTON)

    if amount_ton < Decimal(str(payment_config.MIN_TON_PER_SWAP)):
        raise QuoteError(
            "amount_too_small",
            f"minimum is {payment_config.MIN_TON_PER_SWAP} TON",
        )

    if amount_ton > Decimal(str(payment_config.MAX_TON_PER_INVOICE)):
        raise QuoteError(
            "amount_too_large",
            f"maximum is {payment_config.MAX_TON_PER_INVOICE} TON",
        )

    price = Decimal(str(price_ton_per_dust))
    if price <= 0:
        raise QuoteError("invalid_price", "market price must be positive")

    gross_dust = (amount_ton / price).quantize(DUST_PRECISION, rounding=ROUND_DOWN)

    fee_bps = int(payment_config.SWAP_FEE_BPS)
    fee_dust = (gross_dust * Decimal(fee_bps) / Decimal(10_000)).quantize(
        DUST_PRECISION, rounding=ROUND_DOWN
    )
    dust_out = (gross_dust - fee_dust).quantize(DUST_PRECISION, rounding=ROUND_DOWN)

    if dust_out <= 0:
        raise QuoteError("dust_too_small", "quote rounds to zero DUST")

    moment = now or datetime.now(timezone.utc)
    expires = moment + timedelta(seconds=payment_config.QUOTE_TTL_SECONDS)

    quote = {
        "quote_id": "SQ-" + uuid4().hex[:14].upper(),
        "user_id": user_id,
        "amount_nanoton": int(amount_nanoton),
        "amount_ton": f"{amount_ton:.9f}".rstrip("0").rstrip("."),
        "rate_ton_per_dust": f"{price:.18f}".rstrip("0").rstrip("."),
        "dust_out": f"{dust_out:.9f}".rstrip("0").rstrip("."),
        "fee_bps": fee_bps,
        "created_at": moment.isoformat(),
        "expires_at": expires.isoformat(),
    }
    quote["signature"] = sign_quote(quote)
    return quote


def quote_is_live(quote: dict, now: datetime | None = None) -> bool:
    moment = now or datetime.now(timezone.utc)
    try:
        expires = datetime.fromisoformat(str(quote["expires_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return moment <= expires


def ensure_quote_usable(quote: dict | None, now: datetime | None = None) -> None:
    """Raise QuoteError unless this quote can still be paid."""

    if not quote:
        raise QuoteError("unknown_quote", "quote not found")

    if not verify_quote_signature(quote):
        raise QuoteError("bad_signature", "quote signature does not verify")

    if quote.get("status") not in {"open", "invoiced"}:
        raise QuoteError(
            "quote_not_open", f"quote is {quote.get('status')}"
        )

    if not quote_is_live(quote, now):
        raise QuoteError("quote_expired", "quote expired before payment")
