"""TON Connect `ton_proof` verification: prove the user controls a wallet.

Signature layout, from the published spec (TON Connect connect.md, "Address
proof signature ton_proof") and the reference verifiers in the TON Connect SDK
demo backend and walletkit:

    message  = "ton-proof-item-v2/"
             ++ workchain        (int32, big-endian)
             ++ address hash     (32 raw bytes)
             ++ domain length    (uint32, little-endian)
             ++ domain           (utf-8)
             ++ timestamp        (uint64, little-endian)
             ++ payload          (utf-8)

    digest   = sha256(0xff 0xff ++ "ton-connect" ++ sha256(message))
    verify   = Ed25519(signature, digest, public_key) is valid

A valid signature alone only proves somebody holds a key that signed that
message. It proves nothing about the address unless the address and the key are
bound. The spec binds them two ways: parse the public key out of the wallet's
`walletStateInit`, or call the wallet contract's `get_public_key` getter. This
module implements the second, cheaper half: ask the read-only indexer for the
address's current key and require it to equal the key that signed.

If no provider can answer, the proof is recorded as needing review, never as
verified. That is deliberate: a signed blob with an unbound key is not ownership.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import struct
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from app.ton.address import TonAddressError, parse_address
from config import payments as payment_config

TON_PROOF_PREFIX = b"ton-proof-item-v2/"
TON_CONNECT_PREFIX = b"ton-connect"
SIG_DOMAIN_PREFIX = b"\xff\xff"

VERIFIED = "verified"
FAILED = "failed"
REVIEW = "pending_review"


class ProofError(ValueError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason


@dataclass
class ProofResult:
    status: str
    reason: str
    detail: str = ""
    address: str = ""
    address_normalized: str = ""
    public_key: str = ""
    domain: str = ""
    timestamp: int = 0

    @property
    def ok(self) -> bool:
        return self.status == VERIFIED

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "detail": self.detail,
            "address": self.address,
            "address_normalized": self.address_normalized,
            "domain": self.domain,
            "timestamp": self.timestamp,
        }


def build_proof_digest(
    workchain: int,
    address_hash: bytes,
    domain: str,
    timestamp: int,
    payload: str,
    domain_length_bytes: int | None = None,
) -> bytes:
    """Reconstruct the exact 32-byte digest the wallet signed."""

    if len(address_hash) != 32:
        raise ProofError("bad_address", "address hash must be 32 bytes")

    domain_bytes = domain.encode("utf-8")
    declared_length = (
        len(domain_bytes) if domain_length_bytes is None else int(domain_length_bytes)
    )
    if declared_length != len(domain_bytes):
        raise ProofError(
            "bad_domain_length",
            f"domain lengthBytes {declared_length} != actual {len(domain_bytes)}",
        )

    message = b"".join(
        [
            TON_PROOF_PREFIX,
            struct.pack(">i", int(workchain)),
            address_hash,
            struct.pack("<I", declared_length),
            domain_bytes,
            struct.pack("<Q", int(timestamp)),
            payload.encode("utf-8"),
        ]
    )

    inner = hashlib.sha256(message).digest()
    return hashlib.sha256(SIG_DOMAIN_PREFIX + TON_CONNECT_PREFIX + inner).digest()


def _decode_key(value: str) -> bytes:
    """Accept hex (64 chars) or base64, because wallets differ."""

    raw = (value or "").strip()
    if len(raw) == 64:
        try:
            key = bytes.fromhex(raw)
            if len(key) == 32:
                return key
        except ValueError:
            pass
    padded = raw + "=" * (-len(raw) % 4)
    try:
        key = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProofError("bad_public_key", "public key is not hex or base64") from exc
    if len(key) != 32:
        raise ProofError("bad_public_key", "public key must be 32 bytes")
    return key


def _decode_signature(value: str) -> bytes:
    padded = (value or "").strip() + "=" * (-len(value or "") % 4)
    try:
        signature = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProofError("bad_signature", "signature is not base64") from exc
    if len(signature) != 64:
        raise ProofError("bad_signature", "signature must be 64 bytes")
    return signature


def new_challenge_payload() -> str:
    """64 hex chars: 32 random bytes. Opaque, single-use, stored server-side."""

    return os.urandom(32).hex()


def challenge_expiry(now: datetime | None = None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    return moment.replace(microsecond=0) + __import__("datetime").timedelta(
        seconds=payment_config.WALLET_PROOF_TTL_SECONDS
    )


def verify_ton_proof(
    proof: dict,
    address: str,
    public_key: str,
    expected_domain: str,
    onchain_public_key: str | None,
    now_ts: int | None = None,
    max_skew_seconds: int | None = None,
) -> ProofResult:
    """Check a ton_proof blob. Pure function: no network, no database.

    onchain_public_key is the key the wallet contract reports for `address`
    (hex or base64), or None when it could not be read. None never verifies.
    """

    result = ProofResult(status=FAILED, reason="", domain=expected_domain)

    try:
        workchain, account_id = parse_address(address)
    except TonAddressError as exc:
        result.reason = "bad_address"
        result.detail = str(exc)
        return result

    result.address = address
    result.address_normalized = f"{workchain}:{account_id.hex()}"

    try:
        domain = str((proof or {}).get("domain", {}).get("value", ""))
        length_bytes = (proof or {}).get("domain", {}).get("lengthBytes")
        raw_timestamp = (proof or {}).get("timestamp")
        payload = str((proof or {}).get("payload", ""))
        signature_b64 = str((proof or {}).get("signature", ""))
    except AttributeError:
        result.reason = "malformed_proof"
        result.detail = "proof is not an object"
        return result

    result.domain = domain

    if not expected_domain:
        result.reason = "no_expected_domain"
        result.detail = "DUSTFLOW_WALLET_PROOF_DOMAIN is not configured"
        return result

    if not hmac.compare_digest(domain, expected_domain):
        result.reason = "domain_mismatch"
        result.detail = f"wallet signed for {domain!r}, not {expected_domain!r}"
        return result

    # Wallets send the timestamp as a number or a decimal string; both are fine.
    try:
        timestamp = int(str(raw_timestamp))
    except (TypeError, ValueError):
        result.reason = "bad_timestamp"
        result.detail = "timestamp is not an integer"
        return result

    result.timestamp = timestamp

    moment = int(now_ts if now_ts is not None else time.time())
    skew = int(
        payment_config.WALLET_PROOF_MAX_SKEW_SECONDS
        if max_skew_seconds is None
        else max_skew_seconds
    )
    if abs(moment - timestamp) > skew:
        result.reason = "stale_proof"
        result.detail = f"proof is {abs(moment - timestamp)}s from now, limit {skew}s"
        return result

    try:
        key = _decode_key(public_key)
        signature = _decode_signature(signature_b64)
        digest = build_proof_digest(
            workchain,
            account_id,
            domain,
            timestamp,
            payload,
            None if length_bytes is None else int(length_bytes),
        )
    except ProofError as exc:
        result.reason = exc.reason
        result.detail = exc.detail
        return result

    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )

        Ed25519PublicKey.from_public_bytes(key).verify(signature, digest)
    except ImportError:  # pragma: no cover - dependency guard
        result.reason = "verifier_unavailable"
        result.detail = "cryptography is not installed"
        return result
    except InvalidSignature:
        result.reason = "bad_signature"
        result.detail = "signature does not verify for this address and payload"
        return result
    except Exception as exc:  # noqa: BLE001 - malformed key bytes
        result.reason = "bad_public_key"
        result.detail = type(exc).__name__
        return result

    result.public_key = key.hex()

    # The critical binding step.
    if not onchain_public_key:
        result.status = REVIEW
        result.reason = "key_binding_unavailable"
        result.detail = (
            "signature is valid but the wallet contract key could not be read, "
            "so address ownership is not proven yet"
        )
        return result

    try:
        chain_key = _decode_key(onchain_public_key)
    except ProofError as exc:
        result.status = REVIEW
        result.reason = "key_binding_unavailable"
        result.detail = exc.detail
        return result

    if not hmac.compare_digest(chain_key, key):
        result.reason = "key_mismatch"
        result.detail = "signing key is not the key registered for this address"
        return result

    result.status = VERIFIED
    result.reason = "ok"
    result.detail = "signature valid and key matches the wallet contract"
    return result
