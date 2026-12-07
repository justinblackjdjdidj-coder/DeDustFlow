import os
import json
import hmac
import hashlib
import time
import asyncio
import urllib.request
import urllib.error

from urllib.parse import parse_qsl
from datetime import datetime, timezone

import aiosqlite
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv

from database.db import (
    initialize_db,
    register_user,
    update_username,
    DATABASE_PATH,
    save_wallet_address,
    remove_wallet_address,
    request_withdrawal,
    get_withdrawal,
    get_user,
    get_transactions,
    get_user_withdrawals,
    create_test_payment_intent,
    get_user_payment_intents,
    get_pending_withdrawals,
    update_withdrawal_status,
    get_user_counts,
    search_users,
    admin_credit_user,
    get_admin_audit,
)

from app.mining import get_mining_rate
from app.level_service import get_upgrade_quote

from config.settings import (
    TOKEN_NAME,
    TOKEN_SYMBOL,
    TOKEN_MASTER_ADDRESS,
    BLOCKCHAIN,
)


# ----------------------------------
# CONFIGURATION
# ----------------------------------

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
BOT_USERNAME = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
# Admins come only from ADMIN_TELEGRAM_IDS. The old hardcoded ids were
# removed: a third-party account could credit any balance.
ADMIN_TELEGRAM_IDS: set[int] = set()
ADMIN_TELEGRAM_IDS.update(int(x) for x in os.getenv("ADMIN_TELEGRAM_IDS", "").split(",") if x.strip().isdigit())
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "@DEDUSTFLOWofficialchannel").strip()
CHANNEL_JOIN_URL = os.getenv("CHANNEL_JOIN_URL", "https://t.me/DEDUSTFLOWofficialchannel")

# Channel membership is only enforced when explicitly enabled. It requires the
# bot to be an admin of REQUIRED_CHANNEL; if it is not, Telegram returns an
# error and every API call would fail with 503. Keep it opt-in so a first
# deployment is usable, and turn it on with CHANNEL_GATE_ENABLED=true.
REQUIRE_CHANNEL_MEMBERSHIP = os.getenv(
    "CHANNEL_GATE_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}

DB_PATH = str(DATABASE_PATH)

app = FastAPI(
    title="DustFlow API",
    version="1.0.0",
)


# ----------------------------------
# CORS CONFIGURATION
# ----------------------------------

allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "MINIAPP_ORIGINS",
        "https://shy-feather-b352.dustflow.workers.dev"
    ).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=[
        "Content-Type",
        "X-Telegram-Init-Data",
    ],
)


# ----------------------------------
# DATABASE STARTUP
# ----------------------------------

@app.on_event("startup")
async def startup():
    await initialize_db()


# ----------------------------------
# TELEGRAM AUTHENTICATION
# ----------------------------------

def verify_telegram_data(init_data: str):
    """Verify Telegram Mini App authentication data."""

    if not BOT_TOKEN:
        raise HTTPException(
            status_code=500,
            detail="Bot token is not configured.",
        )

    try:
        data = dict(
            parse_qsl(
                init_data,
                keep_blank_values=True,
            )
        )

        received_hash = data.pop("hash", None)

        if not received_hash:
            raise ValueError("Missing hash")

        data_check_string = "\n".join(
            f"{key}={value}"
            for key, value in sorted(data.items())
        )

        secret_key = hmac.new(
            b"WebAppData",
            BOT_TOKEN.encode(),
            hashlib.sha256,
        ).digest()

        calculated_hash = hmac.new(
            secret_key,
            data_check_string.encode(),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(
            calculated_hash,
            received_hash,
        ):
            raise ValueError("Invalid signature")

        auth_date = int(
            data.get("auth_date", 0)
        )

        current_time = time.time()

        # Reject authentication data older than 24 hours.
        if current_time - auth_date > 86400:
            raise ValueError("Authentication expired")

        # Reject authentication dates too far in the future.
        if auth_date > current_time + 60:
            raise ValueError("Invalid authentication date")

        user_data = json.loads(data["user"])

        if not isinstance(user_data, dict):
            raise ValueError("Invalid user data")

        if "id" not in user_data:
            raise ValueError("Missing Telegram user ID")

        return user_data

    except HTTPException:
        raise

    except Exception as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired Telegram authentication.",
        ) from exc


async def telegram_channel_membership(user_id: int) -> bool:
    if not BOT_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Bot token is not configured."
        )

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/getChatMember"

    payload = json.dumps({
        "chat_id": REQUIRED_CHANNEL,
        "user_id": user_id
    }).encode()

    def fetch():
        req = urllib.request.Request(
            api_url,
            data=payload,
            headers={"Content-Type": "application/json"}
        )

        with urllib.request.urlopen(req, timeout=8) as response:
            return json.loads(response.read().decode())

    try:
        result = await asyncio.to_thread(fetch)

    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Channel verification unavailable. Try again."
        ) from exc

    if not result.get("ok"):
        raise HTTPException(
            status_code=503,
            detail=f"Telegram error: {result}"
        )

    member = result.get("result") or {}
    status = member.get("status")

    return (
        status in {"creator", "administrator", "member"}
        or (
            status == "restricted"
            and member.get("is_member") is True
        )
    )

async def authenticated_user(
    telegram_init_data: str,
    require_channel: bool | None = None,
):
    """Authenticate and register the Telegram user."""

    if require_channel is None:
        require_channel = REQUIRE_CHANNEL_MEMBERSHIP

    if not telegram_init_data:
        raise HTTPException(
            status_code=401,
            detail="Telegram authentication required.",
        )

    user_data = verify_telegram_data(
        telegram_init_data
    )

    user_id = int(user_data["id"])
    if require_channel and not await telegram_channel_membership(user_id):
        raise HTTPException(status_code=403, detail={
            "code": "CHANNEL_MEMBERSHIP_REQUIRED",
            "channel": REQUIRED_CHANNEL,
            "join_url": CHANNEL_JOIN_URL,
        })
    username = user_data.get("username")
    signed_data = dict(parse_qsl(telegram_init_data, keep_blank_values=True))
    start_param = signed_data.get("start_param", "")
    referrer_id = None
    if start_param.startswith("ref_"):
        try:
            referrer_id = int(start_param[4:])
        except ValueError:
            referrer_id = None

    await register_user(
        user_id=user_id,
        username=username,
        referrer_id=referrer_id,
    )

    await update_username(
        user_id=user_id,
        username=username,
    )

    return user_id


# ----------------------------------
# TIME HELPERS
# ----------------------------------

def current_timestamp():
    """Return the current UTC timestamp."""

    return datetime.now(
        timezone.utc
    ).isoformat()


def parse_timestamp(value):
    """Convert an ISO timestamp to a timezone-aware datetime."""

    if not value:
        return None

    parsed = datetime.fromisoformat(value)

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=timezone.utc
        )

    return parsed


# ----------------------------------
# MINING CALCULATIONS
# ----------------------------------

def mining_amount(
    level: int,
    started_at: str | None,
):
    """Calculate mining rewards, capped at 24 hours."""

    start = parse_timestamp(started_at)

    if start is None:
        return 0.0

    now = datetime.now(timezone.utc)

    elapsed_hours = (
        now - start
    ).total_seconds() / 3600

    elapsed_hours = max(
        0,
        min(elapsed_hours, 24),
    )

    rate = get_mining_rate(level)

    return round(
        rate * elapsed_hours,
        4,
    )


# ----------------------------------
# HEALTH CHECK
# ----------------------------------

@app.get("/health")
async def health():
    return {
        "status": "online",
        "service": "DustFlow API",
    }


# ----------------------------------
# DUST MARKET DATA
# ----------------------------------

@app.get("/api/market/dust-ton")
async def dust_ton_market():
    """
    Return read-only DUST/TON market information.

    This endpoint does not execute swaps or
    blockchain transactions.
    """

    token_address = TOKEN_MASTER_ADDRESS

    api_url = (
        "https://api.dexscreener.com/token-pairs/v1/"
        f"ton/{token_address}"
    )

    def fetch_market_data():
        request = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": "DustFlow/1.0"
            },
        )

        with urllib.request.urlopen(
            request,
            timeout=12,
        ) as response:
            return json.loads(
                response.read().decode("utf-8")
            )

    try:
        pairs = await asyncio.to_thread(
            fetch_market_data
        )

    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
    ) as exc:
        raise HTTPException(
            status_code=502,
            detail="Market data provider is temporarily unavailable.",
        ) from exc

    if not isinstance(pairs, list):
        raise HTTPException(
            status_code=502,
            detail="Market data provider returned an unexpected response.",
        )

    def normalize_address(value):
        return str(value or "").strip().lower()

    target_address = normalize_address(
        token_address
    )

    ton_pairs = []

    for pair in pairs:
        if not isinstance(pair, dict):
            continue

        base = pair.get("baseToken") or {}
        quote = pair.get("quoteToken") or {}

        base_address = normalize_address(
            base.get("address")
        )

        quote_address = normalize_address(
            quote.get("address")
        )

        base_symbol = str(
            base.get("symbol") or ""
        ).upper()

        quote_symbol = str(
            quote.get("symbol") or ""
        ).upper()

        try:
            price_native = float(
                pair.get("priceNative")
            )

        except (TypeError, ValueError):
            continue

        if price_native <= 0:
            continue

        # DUST is the base token.
        # priceNative represents TON per DUST.
        if (
            base_address == target_address
            and quote_symbol == "TON"
        ):
            price_ton_per_dust = price_native

        # TON is the base token.
        # Invert to obtain TON per DUST.
        elif (
            quote_address == target_address
            and base_symbol == "TON"
        ):
            price_ton_per_dust = (
                1.0 / price_native
            )

        else:
            continue

        liquidity = pair.get("liquidity") or {}

        try:
            liquidity_usd = float(
                liquidity.get("usd") or 0
            )

        except (TypeError, ValueError):
            liquidity_usd = 0.0

        ton_pairs.append({
            "pair": pair,
            "price_ton_per_dust": (
                price_ton_per_dust
            ),
            "liquidity_usd": liquidity_usd,
        })

    if not ton_pairs:
        raise HTTPException(
            status_code=503,
            detail="No DUST/TON market pair was found.",
        )

    # Select the pair with the highest reported liquidity.
    selected = max(
        ton_pairs,
        key=lambda item: item["liquidity_usd"],
    )

    pair = selected["pair"]

    try:
        price_usd = float(
            pair.get("priceUsd") or 0
        )

    except (TypeError, ValueError):
        price_usd = 0.0

    volume = pair.get("volume") or {}
    changes = pair.get("priceChange") or {}

    return {
        "token_name": TOKEN_NAME,
        "token_symbol": TOKEN_SYMBOL,
        "blockchain": BLOCKCHAIN,
        "token_address": token_address,
        "pair_address": pair.get("pairAddress"),
        "dex": pair.get("dexId"),
        "price_ton_per_dust": (
            selected["price_ton_per_dust"]
        ),
        "price_usd": price_usd or None,
        "liquidity_usd": (
            selected["liquidity_usd"]
        ),
        "volume_24h_usd": volume.get("h24"),
        "price_change_24h_percent": (
            changes.get("h24")
        ),
        "market_url": pair.get("url"),
        "updated_at": current_timestamp(),
        "data_source": "DEX Screener",
    }


# ----------------------------------
# CREATE SESSION
# ----------------------------------

@app.get("/api/channel/status")
async def channel_status(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    """Check required-channel membership when the Mini App is opened."""
    if not x_telegram_init_data:
        raise HTTPException(status_code=401, detail="Open DustFlow inside Telegram.")
    user_data = verify_telegram_data(x_telegram_init_data)
    user_id = int(user_data["id"])
    if not REQUIRED_CHANNEL:
        return {"is_member": True, "join_url": CHANNEL_JOIN_URL}
    is_member = await telegram_channel_membership(user_id)
    return {"is_member": is_member, "join_url": CHANNEL_JOIN_URL}


@app.post("/api/session")
async def create_session(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    return {
        "authenticated": True,
        "user_id": user_id,
    }


# ----------------------------------
# USER PROFILE
# ----------------------------------

@app.get("/api/me")
async def get_me(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            """
            SELECT
                user_id,
                username,
                balance,
                level,
                mining_started_at,
                referral_count,
                created_at
            FROM users
            WHERE user_id = ?
            """,
            (user_id,),
        )

        user = await cursor.fetchone()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User account not found.",
        )

    user = dict(user)

    rate = get_mining_rate(
        user["level"]
    )

    return {
        "user_id": user["user_id"],
        "username": user["username"],
        "balance": user["balance"],
        "token_symbol": TOKEN_SYMBOL,
        "level": user["level"],
        "mining_rate": rate,
        "referral_count": user["referral_count"],
        "mining_started_at": (
            user["mining_started_at"]
        ),
        "created_at": user["created_at"],
    }


# ----------------------------------
# MINING STATUS
# ----------------------------------

@app.get("/api/mining/status")
async def mining_status(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        cursor = await db.execute(
            """
            SELECT
                level,
                mining_started_at
            FROM users
            WHERE user_id = ?
            """,
            (user_id,),
        )

        user = await cursor.fetchone()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found.",
        )

    started_at = user["mining_started_at"]

    rate = get_mining_rate(
        user["level"]
    )

    if not started_at:
        return {
            "active": False,
            "rate": rate,
            "mined": 0,
            "token_symbol": TOKEN_SYMBOL,
            "cycle_hours": 24,
            "completed": False,
        }

    start = parse_timestamp(started_at)
    now = datetime.now(timezone.utc)

    elapsed = max(
        0,
        (now - start).total_seconds() / 3600,
    )

    return {
        "active": True,
        "rate": rate,
        "mined": mining_amount(
            user["level"],
            started_at,
        ),
        "token_symbol": TOKEN_SYMBOL,
        "elapsed_hours": round(elapsed, 2),
        "cycle_hours": 24,
        "completed": elapsed >= 24,
    }


# ----------------------------------
# START MINING
# ----------------------------------

@app.post("/api/mining/start")
async def start_mining(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")

        cursor = await db.execute(
            """
            SELECT mining_started_at
            FROM users
            WHERE user_id = ?
            """,
            (user_id,),
        )

        user = await cursor.fetchone()

        if not user:
            await db.rollback()

            raise HTTPException(
                status_code=404,
                detail="User not found.",
            )

        if user[0]:
            await db.rollback()

            return {
                "started": False,
                "message": "A mining cycle already exists.",
            }

        started_at = current_timestamp()

        await db.execute(
            """
            UPDATE users
            SET mining_started_at = ?
            WHERE user_id = ?
            """,
            (
                started_at,
                user_id,
            ),
        )

        await db.commit()

    return {
        "started": True,
        "started_at": started_at,
    }


# ----------------------------------
# CLAIM MINING
# ----------------------------------

@app.post("/api/mining/claim")
async def claim_mining(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        await db.execute("BEGIN IMMEDIATE")

        cursor = await db.execute(
            """
            SELECT
                balance,
                level,
                mining_started_at
            FROM users
            WHERE user_id = ?
            """,
            (user_id,),
        )

        user = await cursor.fetchone()

        if not user:
            await db.rollback()

            raise HTTPException(
                status_code=404,
                detail="User not found.",
            )

        started_at = user["mining_started_at"]

        if not started_at:
            await db.rollback()

            raise HTTPException(
                status_code=400,
                detail="Start mining first.",
            )

        reward = mining_amount(
            user["level"],
            started_at,
        )

        if reward <= 0:
            await db.rollback()

            raise HTTPException(
                status_code=400,
                detail="No mining reward available yet.",
            )

        new_balance = round(
            user["balance"] + reward,
            4,
        )

        new_start = current_timestamp()

        await db.execute(
            """
            UPDATE users
            SET
                balance = ?,
                mining_started_at = ?
            WHERE user_id = ?
            """,
            (
                new_balance,
                new_start,
                user_id,
            ),
        )

        await db.execute(
            """
            INSERT INTO transactions (
                user_id,
                amount,
                transaction_type,
                description,
                created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                reward,
                "mining_reward",
                "DustFlow mining cycle claim",
                new_start,
            ),
        )

        await db.commit()

    return {
        "claimed": True,
        "reward": reward,
        "token_symbol": TOKEN_SYMBOL,
        "balance": new_balance,
        "next_cycle_started_at": new_start,
    }

# ----------------------------------
# WALLET LINKING
# ----------------------------------

from pydantic import BaseModel, Field


class WalletRequest(BaseModel):
    wallet_address: str = Field(
        min_length=10,
        max_length=150,
    )


@app.post("/api/wallet/connect")
async def connect_wallet(
    body: WalletRequest,
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    address = body.wallet_address.strip()

    if not address:
        raise HTTPException(
            status_code=400,
            detail="Wallet address is required.",
        )

    # This stores the address only.
    # It does not verify wallet ownership
    # or initiate a blockchain transaction.
    await save_wallet_address(
        user_id,
        address,
    )

    return {
        "connected": True,
        "wallet_address": address,
        "verified": False,
        "message": "Wallet address saved.",
    }


@app.post("/api/wallet/disconnect")
async def disconnect_wallet(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    await remove_wallet_address(user_id)

    return {
        "disconnected": True,
    }


async def notify_admins_withdrawal(request_record: dict) -> bool:
    """Send a lightweight Telegram notice; this does not approve or pay a request."""
    if not BOT_TOKEN or not ADMIN_TELEGRAM_IDS:
        return False
    text = (
        "DustFlow withdrawal request received\n"
        f"Request: {request_record.get('request_id')}\n"
        f"User ID: {request_record.get('user_id')}\n"
        f"Amount: {request_record.get('amount')} DUST\n"
        "Status: pending review (no payout sent)"
    )
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    def send(chat_id: int):
        payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
        request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=8) as response:
            return response.status == 200
    delivered = False
    for admin_id in ADMIN_TELEGRAM_IDS:
        try:
            delivered = await asyncio.to_thread(send, admin_id) or delivered
        except (urllib.error.URLError, TimeoutError):
            continue
    return delivered


# ----------------------------------
# WITHDRAWAL REQUEST
# ----------------------------------

class WithdrawalRequest(BaseModel):
    amount: float = Field(
        gt=0,
        le=1000000000,
    )


@app.post("/api/withdrawals/request")
async def create_withdrawal(
    body: WithdrawalRequest,
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    if body.amount < 10000:
        raise HTTPException(
            status_code=400,
            detail="Minimum withdrawal is 10,000 DUST.",
        )

    try:
        result = await request_withdrawal(
            user_id,
            body.amount,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    if not result:
        raise HTTPException(
            status_code=400,
            detail="Withdrawal request could not be created.",
        )

    admin_notified = await notify_admins_withdrawal(result)

    return {
        "requested": True,
        "request": result,
        "message": (
            "Your withdrawal request has been recorded. "
            "It is not an on-chain payment."
        ),
        "admin_notification_sent": admin_notified,
    }


# ----------------------------------
# WITHDRAWAL STATUS
# ----------------------------------

@app.get("/api/withdrawals/{request_id}")
async def withdrawal_status(
    request_id: str,
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    request = await get_withdrawal(
        request_id
    )

    if not request:
        raise HTTPException(
            status_code=404,
            detail="Withdrawal request not found.",
        )

    # Users may only view their own request.
    if int(request["user_id"]) != user_id:
        raise HTTPException(
            status_code=403,
            detail="You cannot view this request.",
        )

    return request

# ---- Vault quote (informational only; no payment) ----
@app.get("/api/vault/quote")
async def vault_quote(x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    user_id = await authenticated_user(x_telegram_init_data)
    user = await get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    return get_upgrade_quote(int(user["level"]))

# ---- Referral info (links/count only; no reward logic) ----

_bot_username_cache: str = ""


def resolve_bot_username() -> str:
    """Return the bot's @username, asking Telegram once if it is not in env.

    Errors are swallowed on purpose: the request URL contains the bot token and
    must never end up in a log line.
    """

    global _bot_username_cache

    if _bot_username_cache:
        return _bot_username_cache
    if not BOT_TOKEN:
        return ""

    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/getMe"
        with urllib.request.urlopen(url, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        _bot_username_cache = (payload.get("result") or {}).get("username") or ""
    except Exception:  # noqa: BLE001 - never surface the token in an error
        return ""

    return _bot_username_cache

@app.get("/api/referrals")
async def referral_info(
    x_telegram_init_data: str = Header(
        default="",
        alias="X-Telegram-Init-Data",
    ),
):
    user_id = await authenticated_user(
        x_telegram_init_data
    )

    user = await get_user(user_id)

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found.",
        )

    link = (
        f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"
        if BOT_USERNAME
        else None
    )

    # BOT_USERNAME is only needed to build the invite link. If it was not set in
    # the environment, ask Telegram once for the bot's own username so referral
    # links are never null.
    if not link:
        username = resolve_bot_username()
        if username:
            link = f"https://t.me/{username}?start=ref_{user_id}"

    return {
        "referral_count": int(
            user.get("referral_count") or 0
        ),
        "invite_link": link,
        "tracking_enabled": True,
        "reward_status": "count_only",
        "note": (
            "Referral attribution and counting are live. "
            "No referral reward is paid out yet and the balance "
            "has no cash or transfer value."
        ),
    }


# NOTE: a second, shadowing definition of `referral_info` used to sit here and
# reported "tracking_enabled: False / not implemented", contradicting the real
# behaviour. It was removed; the endpoint above is the only one.

# ---- User-only account history ----
@app.get("/api/transactions")
async def transaction_history(x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    user_id = await authenticated_user(x_telegram_init_data)
    return {"transactions": await get_transactions(user_id)}

@app.get("/api/withdrawals")
async def withdrawal_history(x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    user_id = await authenticated_user(x_telegram_init_data)
    return {"requests": await get_user_withdrawals(user_id)}

# ---- Read-only spot-price swap estimate; never executes a transaction ----
from pydantic import BaseModel, Field

class SwapQuoteRequest(BaseModel):
    asset_in: str = Field(pattern="^(TON|DUST)$")
    amount: float = Field(gt=0, le=1_000_000_000)

@app.post("/api/swap/quote")
async def swap_quote(body: SwapQuoteRequest, x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    await authenticated_user(x_telegram_init_data)
    market = await dust_ton_market()
    price = float(market["price_ton_per_dust"])
    if price <= 0:
        raise HTTPException(status_code=503, detail="No valid market price available.")
    if body.asset_in == "TON":
        asset_out, output = "DUST", body.amount / price
    else:
        asset_out, output = "TON", body.amount * price
    return {"asset_in": body.asset_in, "amount_in": body.amount, "asset_out": asset_out,
            "amount_out": round(output, 9), "price_ton_per_dust": price,
            "pair_address": market.get("pair_address"), "quote_type": "spot-price estimate",
            "execution_enabled": False,
            "warning": "No router, fees, slippage, or blockchain transaction is involved."}

# ---- Test-only upgrade payment record; no payment request or verification ----
class TestPaymentIntentRequest(BaseModel):
    target_level: int = Field(ge=2, le=200)
    asset: str = Field(pattern="^(TON|DUST)$")

@app.post("/api/payments/test-intent")
async def create_test_intent(body: TestPaymentIntentRequest, x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    user_id = await authenticated_user(x_telegram_init_data)
    user = await get_user(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    quote = get_upgrade_quote(int(user["level"]))
    if not quote.get("success") or quote["next_level"] != body.target_level:
        raise HTTPException(status_code=400, detail="Target is not the next available upgrade.")
    amount = float(quote["price_ton"])
    if body.asset == "DUST":
        market = await dust_ton_market()
        amount /= float(market["price_ton_per_dust"])
    intent = await create_test_payment_intent(user_id, "vault_upgrade", body.asset, amount, body.target_level)
    return {"intent": intent, "message": "TEST RECORD ONLY. No funds were requested, transferred, or verified."}

@app.get("/api/payments/test-intents")
async def test_intent_history(x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    user_id = await authenticated_user(x_telegram_init_data)
    return {"intents": await get_user_payment_intents(user_id), "mode": "test_only"}


# ---- Admin-only withdrawal request review (no payout execution) ----
class WithdrawalReviewRequest(BaseModel):
    status: str = Field(pattern="^(processing|rejected)$")
    admin_note: str | None = Field(default=None, max_length=500)

async def require_admin(init_data: str) -> int:
    user_id = await authenticated_user(init_data)
    if not ADMIN_TELEGRAM_IDS or user_id not in ADMIN_TELEGRAM_IDS:
        raise HTTPException(status_code=403, detail="Admin access is not configured for this account.")
    return user_id

@app.get("/api/admin/withdrawals/pending")
async def admin_pending_withdrawals(x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    await require_admin(x_telegram_init_data)
    return {"requests": await get_pending_withdrawals()}

@app.post("/api/admin/withdrawals/{request_id}/review")
async def admin_review_withdrawal(request_id: str, body: WithdrawalReviewRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    await require_admin(x_telegram_init_data)
    try:
        request = await update_withdrawal_status(request_id, body.status, admin_note=body.admin_note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"request": request, "note": "Review status updated. No payout was sent."}


# ----------------------------------
# ADMIN DASHBOARD AND USER MANAGEMENT
# ----------------------------------

@app.get("/api/admin/dashboard")
async def admin_dashboard(x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    await require_admin(x_telegram_init_data)
    return {**(await get_user_counts()), "admins": sorted(ADMIN_TELEGRAM_IDS),
            "required_channel": REQUIRED_CHANNEL, "payment_mode": "test_only",
            "live_crypto_execution": False}


@app.get("/api/admin/users")
async def admin_users(q: str = "", limit: int = 50,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    await require_admin(x_telegram_init_data)
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=400, detail="Limit must be between 1 and 100.")
    if not q.strip():
        return {"users": [], "message": "Supply a Telegram ID or username in q."}
    return {"users": await search_users(q, limit)}


class AdminCreditRequest(BaseModel):
    user_id: int = Field(gt=0)
    amount: float = Field(gt=0, le=1_000_000_000)
    reason: str = Field(min_length=1, max_length=300)


@app.post("/api/admin/users/credit")
async def admin_credit(body: AdminCreditRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    admin_id = await require_admin(x_telegram_init_data)
    try:
        user = await admin_credit_user(admin_id, body.user_id, body.amount, body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"updated": True, "user": {"user_id": user["user_id"],
            "balance": user["balance"], "level": user["level"]},
            "audit_logged": True, "balance_type": "internal_in_app_only"}


@app.get("/api/admin/audit")
async def admin_audit(limit: int = 100,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data")):
    await require_admin(x_telegram_init_data)
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=400, detail="Limit must be between 1 and 200.")
    return {"records": await get_admin_audit(limit)}


# ----------------------------------
# LIVE PAYMENT ROUTES (env-gated)
# ----------------------------------
# These are the real integration surface for TON payments: each route calls
# app/payments_service.py, which reads the chain through the configured indexer,
# matches the transfer to an invoice and only then credits. Nothing here signs,
# broadcasts or moves funds, and payouts stay manual + admin approved.
#
# Nothing is live by default. Every service entry point calls ensure_*_ready(),
# which refuses unless the operator set the matching env flags (payments on,
# provider, treasury, network, review approval) and the config is consistent.
# A refusal is a 409 with a code, never a credit.

from app import payments_service
from app.payments_service import FlowRefused
from config.payments import PaymentConfigurationError
from config import payments as payment_config


def _flow_error(exc) -> HTTPException:
    """A refusal is a 409 with a machine-readable code, never a 500, never a credit."""

    if isinstance(exc, PaymentConfigurationError):
        return HTTPException(
            status_code=409,
            detail={
                "code": getattr(exc, "code", "payments_disabled"),
                "message": str(exc),
            },
        )

    return HTTPException(
        status_code=409,
        detail={"code": exc.reason, "message": exc.detail},
    )


@app.get("/api/payments/network")
async def payments_network():
    """Public: which network the build talks to and every blocker that is set."""

    return payment_config.network_state()


class UpgradeInvoiceRequest(BaseModel):
    target_level: int | None = Field(default=None, ge=2, le=200)


@app.post("/api/payments/upgrade/invoice")
async def payments_upgrade_invoice(
    body: UpgradeInvoiceRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.create_upgrade_invoice(
            user_id, target_level=body.target_level
        )
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


class InvoiceRef(BaseModel):
    invoice_id: str = Field(min_length=1, max_length=120)


@app.post("/api/payments/upgrade/check")
async def payments_upgrade_check(
    body: InvoiceRef,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    """Read-only check: verifies the transfer and credits the level if it matches."""

    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.check_and_credit_upgrade(
            body.invoice_id, user_id=user_id
        )
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


class PaymentSwapQuoteRequest(BaseModel):
    amount_ton: float = Field(gt=0, le=500)


@app.post("/api/payments/swap/quote")
async def payments_swap_quote(
    body: PaymentSwapQuoteRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    """Signed, short-lived TON -> DUST quote at the server's own price."""

    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.quote_swap(
            user_id, int(round(body.amount_ton * payments_service.NANOTON))
        )
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


class SwapInvoiceRequest(BaseModel):
    quote_id: str = Field(min_length=1, max_length=120)


@app.post("/api/payments/swap/invoice")
async def payments_swap_invoice(
    body: SwapInvoiceRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.create_swap_invoice(user_id, body.quote_id)
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


@app.post("/api/payments/swap/check")
async def payments_swap_check(
    body: InvoiceRef,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.check_and_credit_swap(
            body.invoice_id, user_id=user_id
        )
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


@app.get("/api/payments/swap/status")
async def payments_swap_status(
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    user_id = await authenticated_user(x_telegram_init_data)
    return await payments_service.swap_status(user_id)


class WalletChallengeRequest(BaseModel):
    address: str = Field(min_length=1, max_length=120)


@app.post("/api/wallet/challenge")
async def wallet_challenge(
    body: WalletChallengeRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    """Issue a single-use ton_proof payload for the connected wallet to sign."""

    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.issue_wallet_challenge(user_id, body.address)
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


class WalletProofRequest(BaseModel):
    address: str = Field(min_length=1, max_length=120)
    proof: dict
    public_key: str = Field(min_length=1, max_length=200)


@app.post("/api/wallet/proof")
async def wallet_proof_route(
    body: WalletProofRequest,
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    user_id = await authenticated_user(x_telegram_init_data)
    try:
        return await payments_service.verify_wallet_proof(
            user_id, body.address, body.proof, body.public_key
        )
    except (FlowRefused, PaymentConfigurationError) as exc:
        raise _flow_error(exc) from exc


@app.get("/api/wallet/proof/status")
async def wallet_proof_status_route(
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
):
    user_id = await authenticated_user(x_telegram_init_data)
    return await payments_service.wallet_proof_status(user_id)


# ----------------------------------
# MINI APP (served by this same app)
# ----------------------------------
# The front-end lives in miniapp/ and calls this API. Serving it from the same
# origin means the Mini App works from one HTTPS URL, with no CORS and no
# second deployment.

MINIAPP_DIR = Path(__file__).resolve().parent.parent / "miniapp"

if MINIAPP_DIR.is_dir():
    app.mount(
        "/app",
        StaticFiles(directory=str(MINIAPP_DIR), html=True),
        name="miniapp",
    )


@app.get("/", include_in_schema=False)
async def root():
    if MINIAPP_DIR.is_dir():
        return RedirectResponse(url="/app/")
    return {"service": "DustFlow API", "health": "/health"}
