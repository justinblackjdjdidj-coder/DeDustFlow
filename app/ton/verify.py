"""Server-side verification of an incoming TON payment against an invoice.

This is the part that decides whether money arrived. It has to answer a
narrow question: is there exactly ONE on-chain transfer to our address that
carries this invoice's amount and this invoice's comment, once, with enough
confirmations, and is it not already spent?

Why the comment is not trusted on its own: anyone can send TON with any comment
to our address, including a comment copied from someone else's pending invoice.
So a match needs destination AND exact amount AND exact comment AND an unused
transaction hash. Copying a comment does not help an attacker unless they also
pay the exact amount, and when they do, the credit can only be applied once
because ton_payments.tx_hash is UNIQUE. The real risk of a copied comment is
that it pays someone ELSE's invoice: the money arrives, but the wrong user's
invoice looks paid. That is why verification also flags ambiguity instead of
guessing, and why an operator should watch the audit log.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.ton.address import same_address
from app.ton.provider import (
    ProviderError,
    ProviderUnavailable,
    TonPaymentProvider,
    TonTransaction,
)
from config import payments as payment_config

# Reason codes. Anything that is not "credited" means: do not credit.
CREDITED = "credited"
NO_PAYMENT = "no_payment_found"
EXPIRED = "invoice_expired"
NOT_PENDING = "invoice_not_pending"
UNKNOWN_INVOICE = "unknown_invoice"
COMMENT_MISMATCH = "comment_mismatch"
AMOUNT_MISMATCH = "amount_mismatch"
INSUFFICIENT_CONFIRMATIONS = "insufficient_confirmations"
FAILED_TRANSACTION = "failed_transaction"
REPLAY = "replay"
AMBIGUOUS = "ambiguous_match"
PROVIDER_UNAVAILABLE = "provider_unavailable"
PROVIDER_ERROR = "provider_error"


@dataclass
class VerificationResult:
    ok: bool
    reason: str
    detail: str = ""
    transaction: TonTransaction | None = None
    invoice: dict | None = None
    diagnostics: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "detail": self.detail,
            "tx_hash": self.transaction.tx_hash if self.transaction else None,
            "amount_nanoton": (
                self.transaction.amount_nanoton if self.transaction else None
            ),
            "confirmations": (
                self.transaction.confirmations if self.transaction else None
            ),
            "invoice_id": (self.invoice or {}).get("invoice_id"),
        }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def comment_matches(expected: str, actual: str | None) -> bool:
    """Exact comment comparison after trimming transport whitespace.

    Case-sensitive on purpose: "df-up-abcd" is not the invoice comment, and
    treating near-misses as a match is how spoofed memos get accepted.
    """

    return (actual or "").strip() == (expected or "").strip()


def amount_matches(expected_nanoton: int, actual_nanoton: int) -> bool:
    if actual_nanoton < expected_nanoton:
        return False
    if actual_nanoton == expected_nanoton:
        return True
    if payment_config.AMOUNT_MATCH_MODE != "at_least":
        return False
    tolerance = payment_config.MAX_OVERPAY_NANOTON
    return tolerance > 0 and (actual_nanoton - expected_nanoton) <= tolerance


def _evaluate(
    tx: TonTransaction,
    invoice: dict,
    seen_hashes: set[str],
) -> tuple[str, str]:
    """Return (reason_code, human_detail) for one candidate transfer."""

    if not same_address(tx.destination, invoice["destination"]):
        return "destination_mismatch", "different destination"

    if tx.tx_hash.lower() in seen_hashes:
        return REPLAY, f"transaction {tx.tx_hash} was already credited"

    if tx.aborted or not tx.success:
        return FAILED_TRANSACTION, "transaction did not complete successfully"

    if int(tx.confirmations) < payment_config.MIN_CONFIRMATIONS:
        return (
            INSUFFICIENT_CONFIRMATIONS,
            f"{tx.confirmations} confirmation(s), need "
            f"{payment_config.MIN_CONFIRMATIONS}",
        )

    if not comment_matches(invoice["comment"], tx.comment):
        return COMMENT_MISMATCH, "payment comment does not match the invoice"

    if not amount_matches(int(invoice["amount_nanoton"]), int(tx.amount_nanoton)):
        return (
            AMOUNT_MISMATCH,
            f"paid {tx.amount_nanoton} nanoton, invoice is "
            f"{invoice['amount_nanoton']}",
        )

    return CREDITED, "matched"


async def verify_invoice_payment(
    invoice: dict | None,
    provider: TonPaymentProvider,
    now: datetime | None = None,
    seen_hashes: set[str] | None = None,
    limit: int = 100,
) -> VerificationResult:
    """Decide whether invoice is paid. Read-only: never credits anything."""

    if not invoice:
        return VerificationResult(False, UNKNOWN_INVOICE, "invoice not found")

    if invoice.get("status") != "pending":
        return VerificationResult(
            False,
            NOT_PENDING,
            f"invoice is {invoice.get('status')}",
            invoice=invoice,
        )

    moment = now or _now()
    expires = _parse_time(invoice.get("expires_at"))
    if expires and moment > expires:
        # A payment that lands after expiry is deliberately not auto-credited:
        # it needs a human, because the price/level it was for may be stale.
        return VerificationResult(
            False, EXPIRED, "invoice expired before the payment was verified",
            invoice=invoice,
        )

    seen = seen_hashes or set()

    try:
        candidates = await provider.list_incoming(
            invoice["destination"], limit=limit
        )
    except ProviderUnavailable as exc:
        return VerificationResult(False, PROVIDER_UNAVAILABLE, str(exc), invoice=invoice)
    except ProviderError as exc:
        return VerificationResult(False, PROVIDER_ERROR, str(exc), invoice=invoice)

    if not candidates:
        return VerificationResult(
            False, NO_PAYMENT, "no incoming transfers found", invoice=invoice
        )

    matches: list[TonTransaction] = []
    diagnostics: list[dict] = []

    for tx in candidates:
        reason, detail = _evaluate(tx, invoice, seen)
        diagnostics.append(
            {
                "tx_hash": tx.tx_hash,
                "amount_nanoton": tx.amount_nanoton,
                "comment": tx.comment,
                "confirmations": tx.confirmations,
                "reason": reason,
                "detail": detail,
            }
        )
        if reason == CREDITED:
            matches.append(tx)

    if not matches:
        # Report the most informative failure: prefer a payment that matched the
        # comment but not something else, since that is the interesting case.
        priority = [
            REPLAY,
            AMOUNT_MISMATCH,
            INSUFFICIENT_CONFIRMATIONS,
            FAILED_TRANSACTION,
            COMMENT_MISMATCH,
            "destination_mismatch",
        ]
        for code in priority:
            hit = next((d for d in diagnostics if d["reason"] == code), None)
            if hit:
                return VerificationResult(
                    False, code, hit["detail"], invoice=invoice,
                    diagnostics=diagnostics,
                )
        return VerificationResult(
            False, NO_PAYMENT, "no matching transfer", invoice=invoice,
            diagnostics=diagnostics,
        )

    if len(matches) > 1:
        # Two valid-looking payments for one invoice: never pick one silently.
        return VerificationResult(
            False,
            AMBIGUOUS,
            f"{len(matches)} transfers match this invoice; needs review",
            invoice=invoice,
            diagnostics=diagnostics,
        )

    return VerificationResult(
        True, CREDITED, "matched", transaction=matches[0], invoice=invoice,
        diagnostics=diagnostics,
    )
