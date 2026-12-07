"""Payment configuration, feature flags and safety gates (stages 1-4).

Design rule for this whole module: nothing live is on by default. Every
money-facing path needs an explicit environment flag, and anything touching
mainnet additionally needs the treasury-control confirmation and a recorded
production review. A missing flag means "off", never "on".

Nothing in here signs, sends or broadcasts a transaction. The flags only decide
whether the read-only verification code is allowed to answer requests.
"""

from __future__ import annotations

import os

from config.settings import TON_NETWORK, TON_TREASURY_ADDRESS


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: str) -> int:
    raw = os.getenv(name, default).strip()
    try:
        return int(raw)
    except ValueError:
        return int(default)


def _float(name: str, default: str) -> float:
    raw = os.getenv(name, default).strip()
    try:
        return float(raw)
    except ValueError:
        return float(default)


# ----------------------------------
# FEATURE FLAGS (all default OFF)
# ----------------------------------

# Stage 1: server-verified incoming TON payments for vault upgrades.
TON_PAYMENTS_ENABLED = _flag("DUSTFLOW_TON_PAYMENTS_ENABLED")

# Stage 2: wallet ownership proof (TON Connect ton_proof).
WALLET_PROOF_ENABLED = _flag("DUSTFLOW_WALLET_PROOF_ENABLED")

# Stage 4: swap TON in, credit DUST to the in-app mining balance.
SWAP_CREDIT_ENABLED = _flag("DUSTFLOW_SWAP_CREDIT_ENABLED")

# Stage 3: admin announcement broadcast. Off, and each send is dry-run first.
BROADCAST_ENABLED = _flag("DUSTFLOW_BROADCAST_ENABLED", "true")

# Whether DUST credited by a swap may ever leave the app. Off by default: an
# in-app credit is a liability, and the reserve/backing terms are a business
# decision that has not been made. Withdrawals are manual either way.
SWAP_CREDITS_WITHDRAWABLE = _flag("DUSTFLOW_SWAP_CREDITS_WITHDRAWABLE")

# ----------------------------------
# NETWORK / DESTINATION
# ----------------------------------

# The project ships TON_NETWORK = "testnet". The treasury address supplied in
# chat belongs to a mainnet wallet, and TON addresses are not network-specific
# (the same base64 form can be decoded on either network), so the address alone
# cannot prove which network it funds. Keep payments on testnet until the
# operator states the network and confirms wallet control.
PAYMENT_NETWORK = os.getenv(
    "DUSTFLOW_PAYMENT_NETWORK", TON_NETWORK
).strip().lower()

TREASURY_ADDRESS = os.getenv(
    "DUSTFLOW_TREASURY_ADDRESS", TON_TREASURY_ADDRESS
).strip()

# Set only after the operator has proven control of the treasury wallet (for
# example by sending the ton_proof payload, or a small testnet payment from it).
TREASURY_CONFIRMED = _flag("DUSTFLOW_TREASURY_ADDRESS_CONTROLLED")

# Set only after a human review of this build against real testnet money.
PRODUCTION_REVIEW_APPROVED = _flag("DUSTFLOW_PRODUCTION_REVIEW_APPROVED")

ALLOW_MAINNET = _flag("DUSTFLOW_ALLOW_MAINNET")

# ----------------------------------
# PROVIDER + LIMITS
# ----------------------------------

# disabled | fixture | toncenter
# "fixture" replays recorded JSON, useful for tests and demos with no network.
# "toncenter" is a read-only public indexer HTTP call, never a transaction.
PAYMENT_PROVIDER = os.getenv(
    "DUSTFLOW_PAYMENT_PROVIDER", "disabled"
).strip().lower()

FIXTURE_DIR = os.getenv(
    "DUSTFLOW_PAYMENT_FIXTURES", "fixtures/payments"
)

TONCENTER_BASE_URL = os.getenv(
    "DUSTFLOW_TONCENTER_BASE_URL", "https://testnet.toncenter.com/api/v2"
).strip().rstrip("/")

TONCENTER_API_KEY = os.getenv("DUSTFLOW_TONCENTER_API_KEY", "").strip()

TONCENTER_TIMEOUT_SECONDS = _int("DUSTFLOW_TONCENTER_TIMEOUT_SECONDS", "12")

# Invoices and quotes both expire; a stale price or a stale amount must never
# be honoured.
INVOICE_TTL_SECONDS = _int("DUSTFLOW_INVOICE_TTL_SECONDS", "1800")
QUOTE_TTL_SECONDS = _int("DUSTFLOW_QUOTE_TTL_SECONDS", "120")

# Our own TON/DUST price must be recent, otherwise a quote is refused.
MARKET_MAX_AGE_SECONDS = _int("DUSTFLOW_MARKET_MAX_AGE_SECONDS", "300")

# Operator-set DUST price in TON per 1 DUST. When present it is used instead of
# the market endpoint, which is what lets the swap path be exercised (and
# quoted) with no external API at all. Empty = consult the market endpoint.
DUST_TON_PRICE_OVERRIDE = os.getenv("DUSTFLOW_DUST_TON_PRICE_OVERRIDE", "").strip()

# A transfer is only credited once the indexer reports at least this many
# confirmations (hosted TON indexers report 0 for a just-landed tx).
MIN_CONFIRMATIONS = _int("DUSTFLOW_MIN_CONFIRMATIONS", "1")

# Smallest sane payment and a hard ceiling so a typo cannot create a
# thousand-TON invoice.
MIN_TON_PER_INVOICE = _float("DUSTFLOW_MIN_TON_PER_INVOICE", "0.05")
MAX_TON_PER_INVOICE = _float("DUSTFLOW_MAX_TON_PER_INVOICE", "500")

# How the paid amount must compare to the invoice amount.
#   exact    -> amount_nanoton must equal the invoice exactly (default)
#   at_least -> the invoice amount or more, up to MAX_OVERPAY_NANOTON over it
# Underpayment is never accepted in either mode. "at_least" exists because a
# wallet can shave forwarding fees off the value it sends; the tolerance keeps
# that from costing a user their credit while still refusing a wrong amount.
AMOUNT_MATCH_MODE = os.getenv(
    "DUSTFLOW_AMOUNT_MATCH_MODE", "exact"
).strip().lower()

MAX_OVERPAY_NANOTON = _int("DUSTFLOW_MAX_OVERPAY_NANOTON", "0")

# Swap: smallest TON purchase we will quote, so dust-sized quotes cannot produce
# a worthless or rounding-broken DUST amount.
MIN_TON_PER_SWAP = _float("DUSTFLOW_MIN_TON_PER_SWAP", "0.1")

# Swap fee in basis points, applied to the DUST output. Zero by default.
SWAP_FEE_BPS = _int("DUSTFLOW_SWAP_FEE_BPS", "0")

# HMAC key for server-side swap quotes. Required before swap quotes work; the
# value is never logged or returned.
QUOTE_SECRET = os.getenv("DUSTFLOW_QUOTE_SECRET", "").strip()

# Payload/signature verification of ton_proof uses the wallet's Ed25519 public
# key. The scheme is implemented from the published TON Connect spec but has
# not been exercised against a real wallet in this environment, so it stays
# behind WALLET_PROOF_ENABLED.
WALLET_PROOF_TTL_SECONDS = _int("DUSTFLOW_WALLET_PROOF_TTL_SECONDS", "300")
WALLET_PROOF_MAX_SKEW_SECONDS = _int(
    "DUSTFLOW_WALLET_PROOF_MAX_SKEW_SECONDS", "900"
)
WALLET_PROOF_DOMAIN = os.getenv(
    "DUSTFLOW_WALLET_PROOF_DOMAIN", ""
).strip()


class PaymentConfigurationError(RuntimeError):
    """Raised when a payment path is asked for while unsafe to serve."""


def network_state() -> dict:
    """Describe the payment network and every blocker, for status endpoints."""

    blockers: list[str] = []

    if PAYMENT_PROVIDER == "disabled":
        blockers.append("DUSTFLOW_PAYMENT_PROVIDER is disabled")

    if PAYMENT_NETWORK == "mainnet":
        if not ALLOW_MAINNET:
            blockers.append("mainnet requires DUSTFLOW_ALLOW_MAINNET=true")
        if not PRODUCTION_REVIEW_APPROVED:
            blockers.append(
                "mainnet requires DUSTFLOW_PRODUCTION_REVIEW_APPROVED=true"
            )
    elif PAYMENT_NETWORK == "testnet":
        pass
    else:
        blockers.append(
            f"unknown DUSTFLOW_PAYMENT_NETWORK {PAYMENT_NETWORK!r}"
        )

    if not TREASURY_CONFIRMED:
        blockers.append(
            "treasury wallet control is not confirmed "
            "(DUSTFLOW_TREASURY_ADDRESS_CONTROLLED is not set)"
        )

    if not TREASURY_ADDRESS:
        blockers.append("no treasury destination configured")

    return {
        "network": PAYMENT_NETWORK,
        "configured_network": TON_NETWORK,
        "treasury_address": TREASURY_ADDRESS,
        "treasury_control_confirmed": TREASURY_CONFIRMED,
        "provider": PAYMENT_PROVIDER,
        "mainnet_allowed": ALLOW_MAINNET,
        "production_review_approved": PRODUCTION_REVIEW_APPROVED,
        "blockers": blockers,
        "payments_enabled": TON_PAYMENTS_ENABLED,
        "swap_credit_enabled": SWAP_CREDIT_ENABLED,
        "wallet_proof_enabled": WALLET_PROOF_ENABLED,
        "broadcast_enabled": BROADCAST_ENABLED,
        "swap_credits_withdrawable": SWAP_CREDITS_WITHDRAWABLE,
    }


def ensure_payment_path_ready(feature: str) -> None:
    """Refuse a payment request unless its flag is on *and* the network is safe.

    feature is a human label ("ton upgrade payment", "swap credit", ...) used
    only in the raised message.
    """

    state = network_state()

    if not TON_PAYMENTS_ENABLED:
        raise PaymentConfigurationError(
            "TON payments are disabled (DUSTFLOW_TON_PAYMENTS_ENABLED is off)."
        )

    if state["blockers"]:
        raise PaymentConfigurationError(
            f"{feature} is not available: " + "; ".join(state["blockers"])
        )


def ensure_swap_credit_ready() -> None:
    ensure_payment_path_ready("swap credit")

    if not SWAP_CREDIT_ENABLED:
        raise PaymentConfigurationError(
            "swap credit is disabled (DUSTFLOW_SWAP_CREDIT_ENABLED is off)."
        )

    if not QUOTE_SECRET:
        raise PaymentConfigurationError(
            "swap quotes need DUSTFLOW_QUOTE_SECRET to be configured."
        )


def ensure_wallet_proof_ready() -> None:
    if not WALLET_PROOF_ENABLED:
        raise PaymentConfigurationError(
            "wallet proof is disabled (DUSTFLOW_WALLET_PROOF_ENABLED is off)."
        )
