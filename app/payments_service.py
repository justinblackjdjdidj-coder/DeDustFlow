"""Payment flows: upgrade invoices, swap deposits, wallet proof.

This is the only module that combines "read the chain" with "write money".
Every function follows the same shape:

    1. refuse early if the feature flag or network guard says no;
    2. do all reading first (cost: one provider call, never a write);
    3. hand the result to a single transactional credit function that is
       idempotent on tx_hash and refuses a second credit for one invoice;
    4. audit the outcome, including refusals, so a support question has a trail.

Nothing here signs, sends or broadcasts. There is no key in this process that
can spend from the treasury, which is what makes the review/refusal paths safe.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import aiosqlite

from app import swap as swap_quotes
from app import level_service
from app.ton import wallet_proof
from app.ton.address import TonAddressError, normalize_address, same_address
from app.ton.provider import (
    ProviderError,
    ProviderUnavailable,
    TonPaymentProvider,
    get_provider,
)
from app.ton.verify import (
    CREDITED,
    EXPIRED,
    verify_invoice_payment,
)
from config import payments as payment_config
from database import db as user_db
from database import payments_db

log = logging.getLogger(__name__)

NANOTON = 1_000_000_000


class FlowRefused(RuntimeError):
    """A flow was refused. Carries a machine-readable reason for the UI."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason


# ---------------------------------------------------------------- upgrade flow


async def create_upgrade_invoice(
    user_id: int,
    target_level: int | None = None,
    amount_nanoton: int | None = None,
    provider: TonPaymentProvider | None = None,
) -> dict:
    """Stage an upgrade invoice. Returns the invoice dict with the exact memo."""

    payment_config.ensure_payment_path_ready("ton upgrade payment")

    if not payment_config.TREASURY_ADDRESS:
        raise FlowRefused("no_treasury", "no treasury destination configured")

    user = await user_db.get_user(user_id)
    if not user:
        raise FlowRefused("unknown_user", "user does not exist")

    current_level = int(user.get("level") or 1)

    if target_level is None:
        next_level = level_service.get_next_level(current_level)
        if next_level is None:
            raise FlowRefused("max_level", "you have reached the maximum level")
        target_level = next_level

    if int(target_level) <= current_level:
        raise FlowRefused("level_not_higher", "target level is not above current level")

    if amount_nanoton is None:
        try:
            price_ton = level_service.get_upgrade_price(current_level, int(target_level))
        except ValueError as exc:
            raise FlowRefused("unknown_level", str(exc)) from exc
        amount_nanoton = int(Decimal(str(price_ton)) * NANOTON)

    amount_nanoton = int(amount_nanoton)
    if amount_nanoton < int(payment_config.MIN_TON_PER_INVOICE * NANOTON):
        raise FlowRefused(
            "amount_too_small",
            f"minimum is {payment_config.MIN_TON_PER_INVOICE} TON",
        )
    if amount_nanoton > int(payment_config.MAX_TON_PER_INVOICE * NANOTON):
        raise FlowRefused(
            "amount_too_large",
            f"maximum is {payment_config.MAX_TON_PER_INVOICE} TON",
        )

    await payments_db.expire_stale_invoices()

    existing = await payments_db.get_pending_invoice(user_id, "vault_upgrade")
    if existing:
        # One open invoice per user and purpose: two live invoices would make a
        # paid transfer ambiguous about which level it buys.
        return existing

    invoice = await payments_db.create_invoice(
        user_id=user_id,
        purpose="vault_upgrade",
        amount_nanoton=amount_nanoton,
        destination=payment_config.TREASURY_ADDRESS,
        network=payment_config.PAYMENT_NETWORK,
        target_level=int(target_level),
    )

    log.info(
        "upgrade invoice %s for user %s level %s (%s nanoton, %s)",
        invoice["invoice_id"],
        user_id,
        target_level,
        amount_nanoton,
        payment_config.PAYMENT_NETWORK,
    )
    return invoice


async def check_and_credit_upgrade(
    invoice_id: str,
    user_id: int | None = None,
    provider: TonPaymentProvider | None = None,
) -> dict:
    """Verify an invoice and, if exactly one payment matches, credit the level."""

    provider = provider or get_provider()

    invoice = await payments_db.get_invoice(invoice_id)
    if not invoice:
        raise FlowRefused("unknown_invoice", "invoice not found")
    if user_id is not None and int(invoice["user_id"]) != int(user_id):
        raise FlowRefused("not_your_invoice", "invoice belongs to another user")

    if invoice["purpose"] != "vault_upgrade":
        raise FlowRefused("wrong_purpose", "not an upgrade invoice")

    seen = await payments_db.known_tx_hashes(
        {tx for tx in [invoice.get("paid_tx_hash")] if tx}
    )

    result = await verify_invoice_payment(invoice, provider, seen_hashes=seen)

    if not result.ok:
        if result.reason in {EXPIRED}:
            await payments_db.expire_stale_invoices()
        return {
            "credited": False,
            "reason": result.reason,
            "detail": result.detail,
            "invoice": _public_invoice(invoice),
            "diagnostics": result.diagnostics,
        }

    tx = result.transaction
    try:
        credit = await payments_db.credit_upgrade_payment(
            invoice_id=invoice_id,
            tx_hash=tx.tx_hash,
            amount_nanoton=int(tx.amount_nanoton),
            comment=tx.comment or "",
            lt=str(tx.lt),
            confirmations=int(tx.confirmations),
            network=payment_config.PAYMENT_NETWORK,
            raw=tx.raw or {},
        )
    except payments_db.CreditRefused as exc:
        return {
            "credited": False,
            "reason": exc.reason,
            "detail": exc.detail,
            "invoice": _public_invoice(invoice),
            "diagnostics": result.diagnostics,
        }

    log.info(
        "upgrade invoice %s credited: user %s level %s -> %s",
        invoice_id,
        credit["user_id"],
        credit["level_before"],
        credit["level_after"],
    )
    return {
        "credited": True,
        "reason": CREDITED,
        "detail": "level credited",
        "credit": credit,
        "invoice": _public_invoice(await payments_db.get_invoice(invoice_id)),
        "receipt": {
            "tx_hash": tx.tx_hash,
            "amount_ton": f"{int(tx.amount_nanoton) / NANOTON:.9f}".rstrip("0").rstrip("."),
            "comment": tx.comment,
            "confirmations": int(tx.confirmations),
            "network": payment_config.PAYMENT_NETWORK,
        },
    }


def _public_invoice(invoice: dict | None) -> dict | None:
    """Invoice fields safe to show a user (no internal diagnostics)."""

    if not invoice:
        return None
    return {
        "invoice_id": invoice["invoice_id"],
        "purpose": invoice["purpose"],
        "asset": invoice.get("asset", "TON"),
        "amount_nanoton": int(invoice["amount_nanoton"]),
        "amount_ton": invoice["amount_ton"],
        "destination": invoice["destination"],
        "network": invoice["network"],
        "comment": invoice["comment"],
        "status": invoice["status"],
        "created_at": invoice["created_at"],
        "expires_at": invoice["expires_at"],
        "target_level": invoice.get("target_level"),
    }


# ------------------------------------------------------------------ swap flow


async def quote_swap(user_id: int, amount_nanoton: int) -> dict:
    """Server-priced TON -> in-app DUST quote, signed and short-lived."""

    payment_config.ensure_swap_credit_ready()

    amount_nanoton = int(amount_nanoton)
    if amount_nanoton < int(payment_config.MIN_TON_PER_SWAP * NANOTON):
        raise FlowRefused(
            "amount_too_small",
            f"minimum swap is {payment_config.MIN_TON_PER_SWAP} TON",
        )
    if amount_nanoton > int(payment_config.MAX_TON_PER_INVOICE * NANOTON):
        raise FlowRefused(
            "amount_too_large",
            f"maximum swap is {payment_config.MAX_TON_PER_INVOICE} TON",
        )

    rate, observed_at = await _dust_price()
    quote = swap_quotes.build_quote(
        user_id=user_id,
        amount_nanoton=amount_nanoton,
        price_ton_per_dust=rate,
    )
    await payments_db.save_quote(quote)
    await payments_db.write_audit(
        "server",
        None,
        "swap_quote_created",
        "quote",
        quote["quote_id"],
        {
            "user_id": user_id,
            "amount_nanoton": amount_nanoton,
            "dust_out": quote["dust_out"],
            "rate_observed_at": observed_at.isoformat(),
        },
    )
    return quote


async def _dust_price() -> tuple[Decimal, datetime]:
    """Our own DUST/TON reference price, plus when it was observed."""

    override = getattr(payment_config, "DUST_TON_PRICE_OVERRIDE", "") or ""
    if str(override).strip():
        try:
            price = Decimal(str(override).strip())
        except Exception as exc:  # noqa: BLE001 - config typo
            raise FlowRefused(
                "bad_price_override", "DUSTFLOW_DUST_TON_PRICE_OVERRIDE is not a number"
            ) from exc
        if price <= 0:
            raise FlowRefused("bad_price_override", "price must be positive")
        return price, datetime.now(timezone.utc)

    try:
        # Imported lazily: app.api imports this module for its routes.
        from app.api import dust_ton_market

        market = await dust_ton_market()
    except Exception as exc:  # noqa: BLE001 - provider outage must not crash a quote
        market = None
        log.warning("market price lookup failed: %s", type(exc).__name__)

    if not market:
        raise FlowRefused(
            "no_market_price",
            "no DUST/TON price available; set DUSTFLOW_DUST_TON_PRICE_OVERRIDE "
            "or let the market endpoint populate a price",
        )

    price = Decimal(str(market["price_ton_per_dust"]))
    observed_at = _parse_iso(market.get("updated_at")) or datetime.now(timezone.utc)
    age = (datetime.now(timezone.utc) - observed_at).total_seconds()
    if age > payment_config.MARKET_MAX_AGE_SECONDS:
        raise FlowRefused(
            "stale_market_price",
            f"price is {int(age)}s old, limit {payment_config.MARKET_MAX_AGE_SECONDS}s",
        )
    if price <= 0:
        raise FlowRefused("bad_market_price", "market price must be positive")
    return price, observed_at


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


async def create_swap_invoice(
    user_id: int,
    quote_id: str,
    provider: TonPaymentProvider | None = None,
) -> dict:
    """Turn a live quote into an invoice for the same TON amount."""

    payment_config.ensure_swap_credit_ready()

    quote = await payments_db.get_quote(quote_id)
    if not quote:
        raise FlowRefused("unknown_quote", "quote not found")
    if int(quote["user_id"]) != int(user_id):
        raise FlowRefused("not_your_quote", "quote belongs to another user")

    try:
        swap_quotes.ensure_quote_usable(quote)
    except swap_quotes.QuoteError as exc:
        raise FlowRefused(exc.reason, exc.detail) from exc

    await payments_db.expire_stale_invoices()

    if quote.get("invoice_id"):
        existing = await payments_db.get_invoice(quote["invoice_id"])
        if existing and existing["status"] == "pending":
            return {"quote": _public_quote(quote), "invoice": _public_invoice(existing)}

    invoice = await payments_db.create_invoice(
        user_id=user_id,
        purpose="dust_swap",
        amount_nanoton=int(quote["amount_nanoton"]),
        destination=payment_config.TREASURY_ADDRESS,
        network=payment_config.PAYMENT_NETWORK,
        asset="TON",
        ttl_seconds=min(
            payment_config.INVOICE_TTL_SECONDS,
            max(60, int(quote.get("remaining_ttl") or 0) or 600),
        ),
    )
    await payments_db.attach_invoice_to_quote(quote_id, invoice["invoice_id"])

    return {"quote": _public_quote(quote), "invoice": _public_invoice(invoice)}


def _public_quote(quote: dict) -> dict:
    return {
        "quote_id": quote["quote_id"],
        "amount_nanoton": int(quote["amount_nanoton"]),
        "amount_ton": quote["amount_ton"],
        "rate_ton_per_dust": quote["rate_ton_per_dust"],
        "dust_out": quote["dust_out"],
        "fee_bps": quote["fee_bps"],
        "expires_at": quote["expires_at"],
        "invoice_id": quote.get("invoice_id"),
        "status": quote.get("status"),
    }


async def check_and_credit_swap(
    invoice_id: str,
    user_id: int | None = None,
    provider: TonPaymentProvider | None = None,
) -> dict:
    """Verify a swap payment and credit DUST into the in-app mining balance."""

    payment_config.ensure_swap_credit_ready()
    provider = provider or get_provider()

    invoice = await payments_db.get_invoice(invoice_id)
    if not invoice:
        raise FlowRefused("unknown_invoice", "invoice not found")
    if invoice["purpose"] != "dust_swap":
        raise FlowRefused("wrong_purpose", "not a swap invoice")
    if user_id is not None and int(invoice["user_id"]) != int(user_id):
        raise FlowRefused("not_your_invoice", "invoice belongs to another user")

    quote = None
    if invoice.get("quote_id"):
        quote = await payments_db.get_quote(invoice["quote_id"])
    if not quote:
        # Sweep the reverse link: quotes are small and this is rare.
        quote = await _quote_for_invoice(invoice_id)
    if not quote:
        raise FlowRefused("unknown_quote", "invoice has no quote; cannot price credit")

    try:
        _ensure_quote_payable(quote)
    except swap_quotes.QuoteError as exc:
        await payments_db.flag_invoice_for_review(
            invoice_id, exc.reason, {"detail": exc.detail}
        )
        return {
            "credited": False,
            "reason": exc.reason,
            "detail": exc.detail,
            "invoice": _public_invoice(invoice),
        }

    seen = await payments_db.known_tx_hashes(
        {tx for tx in [invoice.get("paid_tx_hash")] if tx}
    )
    result = await verify_invoice_payment(invoice, provider, seen_hashes=seen)

    if not result.ok:
        if result.reason == EXPIRED:
            await payments_db.expire_stale_invoices()
        return {
            "credited": False,
            "reason": result.reason,
            "detail": result.detail,
            "invoice": _public_invoice(invoice),
            "diagnostics": result.diagnostics,
        }

    tx = result.transaction
    try:
        credit = await payments_db.credit_swap_payment(
            invoice_id=invoice_id,
            quote=quote,
            tx_hash=tx.tx_hash,
            amount_nanoton=int(tx.amount_nanoton),
            comment=tx.comment or "",
            lt=str(tx.lt),
            confirmations=int(tx.confirmations),
            network=payment_config.PAYMENT_NETWORK,
            raw=tx.raw or {},
        )
    except payments_db.CreditRefused as exc:
        return {
            "credited": False,
            "reason": exc.reason,
            "detail": exc.detail,
            "invoice": _public_invoice(invoice),
        }

    log.info(
        "swap invoice %s credited %s DUST to balance of user %s",
        invoice_id,
        credit.get("dust_credited"),
        credit.get("user_id"),
    )
    return {
        "credited": True,
        "reason": CREDITED,
        "detail": "DUST credited to in-app mining balance",
        "credit": credit,
        "quote": _public_quote(quote),
        "invoice": _public_invoice(await payments_db.get_invoice(invoice_id)),
        "receipt": {
            "tx_hash": tx.tx_hash,
            "amount_ton": f"{int(tx.amount_nanoton) / NANOTON:.9f}".rstrip("0").rstrip("."),
            "dust_credited": credit.get("dust_credited"),
            "withdrawable": credit.get("withdrawable"),
            "confirmations": int(tx.confirmations),
            "network": payment_config.PAYMENT_NETWORK,
        },
    }


async def _quote_for_invoice(invoice_id: str) -> dict | None:
    async with aiosqlite.connect(payments_db.DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM swap_quotes WHERE invoice_id = ? ORDER BY created_at DESC LIMIT 1",
            (invoice_id,),
        ) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


def _ensure_quote_payable(quote: dict) -> None:
    """ensure_quote_usable equivalent that also accepts a quote already
    attached to an invoice (its status may be 'invoiced' while still live)."""

    if not swap_quotes.verify_quote_signature(quote):
        raise swap_quotes.QuoteError("bad_signature", "quote signature does not verify")
    if quote.get("status") not in {"open", "invoiced"}:
        raise swap_quotes.QuoteError(
            "quote_not_open", f"quote is {quote.get('status')}"
        )
    if not swap_quotes.quote_is_live(quote):
        raise swap_quotes.QuoteError("quote_expired", "quote expired before payment")


async def swap_status(user_id: int, limit: int = 10) -> dict:
    """Read-only history for the swap screen."""

    quotes = await payments_db.list_user_quotes(user_id, limit=limit)
    invoices = await payments_db.list_user_invoices(user_id, limit=limit)
    return {
        "swaps_enabled": payment_config.SWAP_CREDIT_ENABLED,
        "withdrawable": payment_config.SWAP_CREDITS_WITHDRAWABLE,
        "payment_ready": not payment_config.network_state()["blockers"],
        "blockers": payment_config.network_state()["blockers"],
        "quotes": [_public_quote(q) for q in quotes],
        "invoices": [
            _public_invoice(i) for i in invoices if i.get("purpose") == "dust_swap"
        ],
    }


# ------------------------------------------------------------- wallet proof


async def issue_wallet_challenge(
    user_id: int,
    address: str,
    provider: TonPaymentProvider | None = None,
) -> dict:
    """Server-side payload the wallet must sign. Single use, short TTL."""

    payment_config.ensure_wallet_proof_ready()

    if not payment_config.WALLET_PROOF_DOMAIN:
        raise FlowRefused(
            "no_proof_domain",
            "DUSTFLOW_WALLET_PROOF_DOMAIN must be set to the mini-app's origin",
        )

    try:
        normalized = normalize_address(address)
    except TonAddressError as exc:
        raise FlowRefused("bad_address", str(exc)) from exc

    payload = wallet_proof.new_challenge_payload()
    created_at = datetime.now(timezone.utc).isoformat()
    expires_at = (
        datetime.now(timezone.utc)
        + timedelta(seconds=payment_config.WALLET_PROOF_TTL_SECONDS)
    ).isoformat()

    await payments_db.save_challenge(
        payload=payload,
        user_id=user_id,
        domain=payment_config.WALLET_PROOF_DOMAIN,
        created_at=created_at,
        expires_at=expires_at,
    )

    return {
        "payload": payload,
        "address": normalized,
        "domain": payment_config.WALLET_PROOF_DOMAIN,
        "expires_at": expires_at,
        "ton_proof_request": {
            "items": [
                {"name": "ton_addr"},
                {"name": "ton_proof", "payload": payload},
            ]
        },
    }


async def verify_wallet_proof(
    user_id: int,
    address: str,
    proof: dict,
    public_key: str,
    provider: TonPaymentProvider | None = None,
) -> dict:
    """Verify a ton_proof, binding the key to the address via a chain read."""

    payment_config.ensure_wallet_proof_ready()
    provider = provider or get_provider()

    payload = str((proof or {}).get("payload") or "")
    if not payload:
        raise FlowRefused("missing_payload", "proof has no payload")

    challenge = await payments_db.consume_challenge(payload)
    if not challenge:
        raise FlowRefused(
            "unknown_challenge", "payload was not issued by us, or already used"
        )
    if int(challenge["user_id"]) != int(user_id):
        raise FlowRefused("not_your_challenge", "payload belongs to another user")

    expiry = _parse_iso(challenge.get("expires_at"))
    if expiry and datetime.now(timezone.utc) > expiry:
        raise FlowRefused("expired_challenge", "payload expired before it was signed")

    try:
        normalized_address = normalize_address(address)
    except TonAddressError as exc:
        raise FlowRefused("bad_address", str(exc)) from exc

    onchain_key = None
    try:
        onchain_key = await provider.get_wallet_public_key(normalized_address)
    except (ProviderError, ProviderUnavailable) as exc:
        log.warning("wallet key lookup failed: %s", exc)

    result = wallet_proof.verify_ton_proof(
        proof=proof,
        address=address,
        public_key=public_key,
        expected_domain=payment_config.WALLET_PROOF_DOMAIN,
        onchain_public_key=onchain_key,
    )

    await payments_db.record_wallet_proof(
        user_id=user_id,
        address=address,
        address_normalized=result.address_normalized or normalized_address,
        public_key=result.public_key or public_key,
        domain=result.domain,
        proof_timestamp=result.timestamp,
        payload=payload,
        status=result.status,
        reason=result.reason,
    )

    if result.status == wallet_proof.VERIFIED:
        await user_db.save_wallet_address(user_id, result.address_normalized)

    return {
        "verified": result.ok,
        "status": result.status,
        "reason": result.reason,
        "detail": result.detail,
        "address": result.address_normalized,
    }


async def wallet_proof_status(user_id: int) -> dict:
    state = await user_db.get_user(user_id)
    return {
        "wallet_proof_enabled": payment_config.WALLET_PROOF_ENABLED,
        "domain_configured": bool(payment_config.WALLET_PROOF_DOMAIN),
        "wallet_address": (state or {}).get("wallet_address"),
        "proofs": await payments_db.list_wallet_proofs(user_id),
    }
