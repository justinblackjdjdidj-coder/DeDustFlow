"""Read-only TON transaction providers.

Everything here only READS. No provider in this module holds a key that can
sign, no provider can build or send a message, and no provider can broadcast.
Crediting decisions are made by app/ton/verify.py from what a provider reports.

Providers:
  disabled   -> refuses every call (default)
  fixture    -> replays recorded JSON payments, used by tests and dry demos
  toncenter  -> read-only HTTP query against a TON indexer (never a wallet)

Adding a real provider means implementing TonPaymentProvider and making sure it
reports confirmations honestly; verification will not credit without them.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from app.ton.address import TonAddressError, normalize_address
from config import payments as payment_config


class ProviderUnavailable(RuntimeError):
    """Provider is disabled or misconfigured; the caller must not credit."""


class ProviderError(RuntimeError):
    """Provider was reachable but the response could not be trusted."""


@dataclass(frozen=True)
class TonTransaction:
    tx_hash: str
    lt: str
    destination: str
    amount_nanoton: int
    comment: str = ""
    confirmations: int = 0
    success: bool = True
    aborted: bool = False
    timestamp: int = 0
    source: str | None = None
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def amount_ton(self) -> str:
        return f"{self.amount_nanoton / 1_000_000_000:.9f}".rstrip("0").rstrip(".")


class TonPaymentProvider(ABC):
    """Minimal read interface. Implementations must be safe to call offline."""

    name: str = "abstract"

    @abstractmethod
    async def list_incoming(
        self, destination: str, limit: int = 50
    ) -> list[TonTransaction]:
        """Transactions paid TO destination, newest first."""

    async def get_by_hash(self, tx_hash: str) -> TonTransaction | None:
        """Look up one transaction. Default: not supported, return None."""

        return None

    async def get_wallet_public_key(self, address: str) -> str | None:
        """Current signing key of a wallet contract, hex, or None if unknown.

        Read-only (a contract getter). None means "could not bind", never
        "either key is fine": wallet proof verification refuses to verify
        without this.
        """

        return None

    async def aclose(self) -> None:
        return None


# ----------------------------------
# DISABLED
# ----------------------------------

class DisabledProvider(TonPaymentProvider):
    name = "disabled"

    async def list_incoming(self, destination: str, limit: int = 50):
        raise ProviderUnavailable(
            "No TON payment provider configured "
            "(DUSTFLOW_PAYMENT_PROVIDER is disabled)."
        )


# ----------------------------------
# FIXTURES
# ----------------------------------

def _load_fixture_entries(fixture_dir: Path) -> list[dict]:
    entries: list[dict] = []
    if not fixture_dir.exists():
        return entries

    for path in sorted(fixture_dir.glob("*.json")):
        try:
            payload: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProviderError(f"fixture {path.name} is not valid JSON") from exc

        if isinstance(payload, dict):
            entries.extend(payload.get("transactions", []))
        elif isinstance(payload, list):
            entries.extend(payload)
        else:
            raise ProviderError(f"fixture {path.name} has an unexpected shape")
    return entries


def _amount_nanoton(entry: dict) -> int:
    if "amount_nanoton" in entry:
        return int(entry["amount_nanoton"])
    if "amount_ton" in entry:
        return int(round(float(entry["amount_ton"]) * 1_000_000_000))
    raise ProviderError("fixture transaction has no amount")


def _entry_to_transaction(entry: dict) -> TonTransaction:
    destination = str(entry.get("destination", ""))
    try:
        destination = normalize_address(destination)
    except TonAddressError as exc:
        raise ProviderError(f"fixture transaction has a bad destination") from exc

    source = entry.get("source")
    if source:
        try:
            source = normalize_address(str(source))
        except TonAddressError:
            source = None

    return TonTransaction(
        tx_hash=str(entry["tx_hash"]).lower(),
        lt=str(entry.get("lt", "0")),
        destination=destination,
        amount_nanoton=_amount_nanoton(entry),
        comment=str(entry.get("comment") or ""),
        confirmations=int(entry.get("confirmations", 1)),
        success=bool(entry.get("success", True)),
        aborted=bool(entry.get("aborted", False)),
        timestamp=int(entry.get("timestamp", 0)),
        source=source,
        raw=entry,
    )


class FixtureProvider(TonPaymentProvider):
    """Replays a directory of recorded payment JSON files."""

    name = "fixture"

    def __init__(self, fixture_dir: str | os.PathLike | None = None):
        self.fixture_dir = Path(
            fixture_dir or payment_config.FIXTURE_DIR
        ).expanduser()
        self._transactions: list[TonTransaction] | None = None
        self._wallet_keys: dict[str, str] | None = None

    def _keys(self) -> dict[str, str]:
        """Optional "wallet_public_keys": {address: hex key} in any fixture."""

        if self._wallet_keys is None:
            keys: dict[str, str] = {}
            if self.fixture_dir.exists():
                for path in sorted(self.fixture_dir.glob("*.json")):
                    try:
                        payload: Any = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    for raw_address, key in (
                        payload.get("wallet_public_keys") or {}
                    ).items():
                        try:
                            keys[normalize_address(str(raw_address))] = str(key)
                        except TonAddressError:
                            continue
            self._wallet_keys = keys
        return self._wallet_keys

    def _all(self) -> list[TonTransaction]:
        if self._transactions is None:
            self._transactions = [
                _entry_to_transaction(entry)
                for entry in _load_fixture_entries(self.fixture_dir)
            ]
        return self._transactions

    def reload(self) -> None:
        self._transactions = None
        self._wallet_keys = None

    async def get_wallet_public_key(self, address: str) -> str | None:
        try:
            return self._keys().get(normalize_address(address))
        except TonAddressError:
            return None

    async def list_incoming(self, destination: str, limit: int = 50):
        wanted = normalize_address(destination)
        matches = [tx for tx in self._all() if tx.destination == wanted]
        return matches[:limit]

    async def get_by_hash(self, tx_hash: str):
        target = tx_hash.lower()
        for tx in self._all():
            if tx.tx_hash == target:
                return tx
        return None


# ----------------------------------
# TONCENTER (read-only indexer)
# ----------------------------------

def _b64_hash_to_hex(value: str) -> str:
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.b64decode(padded).hex()
    except (binascii.Error, ValueError):
        return value.lower()


def _parse_toncenter_tx(tx: dict) -> TonTransaction | None:
    in_msg = tx.get("in_msg") or {}
    if not in_msg:
        return None

    destination = in_msg.get("destination") or ""
    try:
        destination = normalize_address(destination)
    except TonAddressError:
        return None

    comment = in_msg.get("message") or in_msg.get("comment") or ""
    if not isinstance(comment, str):
        comment = ""

    source = in_msg.get("source") or None
    if source:
        try:
            source = normalize_address(source)
        except TonAddressError:
            source = None

    try:
        value = int(in_msg.get("value") or 0)
    except (TypeError, ValueError):
        return None

    tx_id = tx.get("transaction_id") or {}
    raw_hash = tx_id.get("hash") or tx.get("hash") or ""
    tx_hash = _b64_hash_to_hex(raw_hash)

    utime = int(tx.get("utime") or 0)
    description = tx.get("description") or {}
    compute = description.get("compute_ph") or {}
    aborted = bool(description.get("aborted"))

    # toncenter v2 does not expose a confirmation depth. A transaction that has
    # a block time is treated as one confirmation, which is the minimum the
    # verifier accepts. A production deployment should prefer an indexer that
    # reports real depth.
    confirmations = int(tx.get("confirmations", 1 if utime else 0))

    return TonTransaction(
        tx_hash=tx_hash,
        lt=str(tx_id.get("lt") or tx.get("lt") or "0"),
        destination=destination,
        amount_nanoton=value,
        comment=comment,
        confirmations=confirmations,
        success=bool(compute.get("success", True)) and not aborted,
        aborted=aborted,
        timestamp=utime,
        source=source,
        raw=tx,
    )


class TonCenterProvider(TonPaymentProvider):
    """Read-only queries against a toncenter-compatible indexer (v2 API)."""

    name = "toncenter"

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
    ):
        self.base_url = (
            base_url or payment_config.TONCENTER_BASE_URL
        ).rstrip("/")
        self._api_key = (
            api_key if api_key is not None else payment_config.TONCENTER_API_KEY
        )
        self.timeout = timeout or payment_config.TONCENTER_TIMEOUT_SECONDS
        self._client = None

    def _client_or_create(self):
        if self._client is None:
            try:
                import httpx
            except ImportError as exc:  # pragma: no cover - dependency guard
                raise ProviderUnavailable("httpx is not installed") from exc
            headers = {"Accept": "application/json"}
            if self._api_key:
                headers["X-API-Key"] = self._api_key
            self._client = httpx.AsyncClient(
                base_url=self.base_url, timeout=self.timeout, headers=headers
            )
        return self._client

    async def _get(self, path: str, params: dict) -> dict:
        client = self._client_or_create()
        try:
            response = await client.get(path, params=params)
        except Exception as exc:  # network error: not a credit signal
            raise ProviderError(f"indexer request failed: {type(exc).__name__}") from exc

        if response.status_code != 200:
            raise ProviderError(f"indexer returned HTTP {response.status_code}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError("indexer returned non-JSON") from exc

        if not payload.get("ok", False):
            raise ProviderError("indexer refused the query")

        return payload.get("result") or {}

    async def list_incoming(self, destination: str, limit: int = 50):
        result = await self._get(
            "/getTransactions", {"address": destination, "limit": limit}
        )
        raw_list: Iterable[dict] = result if isinstance(result, list) else []
        parsed = [_parse_toncenter_tx(tx) for tx in raw_list]
        wanted = normalize_address(destination)
        return [
            tx for tx in parsed if tx is not None and tx.destination == wanted
        ]

    async def get_by_hash(self, tx_hash: str):
        try:
            result = await self._get(
                "/getTransactionsByHash", {"hash": tx_hash}
            )
        except ProviderError:
            return None
        raw_list: Iterable[dict] = result if isinstance(result, list) else []
        for tx in raw_list:
            parsed = _parse_toncenter_tx(tx)
            if parsed and parsed.tx_hash == tx_hash.lower():
                return parsed
        return None

    async def get_wallet_public_key(self, address: str) -> str | None:
        """Read a wallet's current key with the `get_public_key` getter.

        This is a contract read, not a message: it cannot move funds. Returns
        None on any failure, which verification treats as "not bound".
        """

        try:
            result = await self._get(
                "/runGetMethod",
                {"address": address, "method": "get_public_key", "stack": []},
            )
        except ProviderError:
            return None

        if not isinstance(result, dict) or result.get("exit_code") not in (0, "0"):
            return None

        stack = result.get("stack") or []
        if not stack or not isinstance(stack[0], list) or len(stack[0]) < 2:
            return None

        try:
            value = int(str(stack[0][1]), 0)
        except (TypeError, ValueError):
            return None
        if value <= 0 or value >= (1 << 256):
            return None
        return value.to_bytes(32, "big").hex()

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None


# ----------------------------------
# FACTORY
# ----------------------------------

def get_provider(name: str | None = None) -> TonPaymentProvider:
    """Alias for build_provider, kept so call sites read naturally."""
    return build_provider(name)


def build_provider(name: str | None = None) -> TonPaymentProvider:
    kind = (name or payment_config.PAYMENT_PROVIDER).strip().lower()

    if kind in {"", "disabled", "off", "none"}:
        return DisabledProvider()
    if kind == "fixture":
        return FixtureProvider()
    if kind == "toncenter":
        return TonCenterProvider()

    raise ProviderUnavailable(f"unknown payment provider {kind!r}")
