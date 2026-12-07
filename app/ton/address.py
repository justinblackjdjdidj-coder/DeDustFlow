"""TON address parsing and comparison helpers (pure stdlib, no network).

TON addresses carry no network marker: testnet and mainnet use the same
workchain + 32-byte account id, and only the format differs. So an address can
never prove which network a payment lands on. That is why the payment module
keeps a separate network setting and refuses mainnet until an operator
confirms both the network and wallet control.
"""

from __future__ import annotations

import base64
import binascii
import hashlib


class TonAddressError(ValueError):
    """Raised when a string is not a parseable TON address."""


_BOUNCEABLE_TAGS = {0x11}
_NON_BOUNCEABLE_TAGS = {0x51}


def crc16_xmodem(data: bytes) -> int:
    """CRC16/XMODEM as used by the TON user-friendly address format."""

    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def parse_address(address: str) -> tuple[int, bytes]:
    """Return (workchain, 32-byte account id) for any supported address form.

    Accepts the 48-character user-friendly base64/base64url form (with or
    without an "EQ..."/"UQ..." style prefix already included) and the raw
    "workchain:hex" form.
    """

    if not isinstance(address, str):
        raise TonAddressError("address must be a string")

    value = address.strip()
    if not value:
        raise TonAddressError("empty address")

    # Raw form: 0:abcdef...
    if ":" in value:
        wc_text, _, hex_part = value.partition(":")
        try:
            workchain = int(wc_text)
        except ValueError as exc:
            raise TonAddressError("bad workchain") from exc
        hex_part = hex_part.strip().lower()
        if len(hex_part) != 64:
            raise TonAddressError("account id must be 32 bytes")
        try:
            account = bytes.fromhex(hex_part)
        except binascii.Error as exc:
            raise TonAddressError("bad hex account id") from exc
        return workchain, account

    # User-friendly form: exactly 48 characters after base64 decoding.
    if len(value) != 48:
        raise TonAddressError("user-friendly address must be 48 characters")

    padded = value + "=" * (-len(value) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError):
        try:
            raw = base64.b64decode(padded.encode("ascii"))
        except (binascii.Error, ValueError) as exc:
            raise TonAddressError("not base64") from exc

    if len(raw) != 36:
        raise TonAddressError("decoded address must be 36 bytes")

    tag, wc_byte, account, checksum = raw[0], raw[1], raw[2:34], raw[34:36]

    if tag not in _BOUNCEABLE_TAGS | _NON_BOUNCEABLE_TAGS:
        raise TonAddressError(f"unknown address tag 0x{tag:02x}")

    expected = crc16_xmodem(raw[:34]).to_bytes(2, "big")
    if checksum != expected:
        raise TonAddressError("address checksum mismatch")

    workchain = int.from_bytes(wc_byte.to_bytes(1, "big"), "big", signed=True)
    return workchain, account


def normalize_address(address: str) -> str:
    """Canonical, comparable form: "<workchain>:<hex account id>"."""

    workchain, account = parse_address(address)
    return f"{workchain}:{account.hex()}"


def same_address(left: str, right: str) -> bool:
    """True when both strings mean the same account, whatever the format."""

    try:
        return normalize_address(left) == normalize_address(right)
    except TonAddressError:
        return False


def to_friendly(address: str, bounceable: bool = True, testnet: bool = True) -> str:
    """Render a user-friendly address. Used for fixtures and display only."""

    workchain, account = parse_address(address)
    tag = 0x11 if bounceable else 0x51
    if testnet and not bounceable:
        tag = 0x51
    payload = bytes([tag]) + workchain.to_bytes(1, "big", signed=True) + account
    payload += crc16_xmodem(payload).to_bytes(2, "big")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def derive_address(seed: str, workchain: int = 0) -> str:
    """Deterministic address from a seed string. Fixtures and tests only."""

    account = hashlib.sha256(("dustflow-address:" + seed).encode()).digest()
    return f"{workchain}:{account.hex()}"
