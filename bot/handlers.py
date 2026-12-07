import logging
import os

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
)

from database.db import (
    register_user,
    get_user,
    get_user_counts,
    search_users,
    admin_credit_user,
)
from app.mining_service import get_mining_status, start_mining, claim_mining
from app.level_service import get_upgrade_quote

log = logging.getLogger(__name__)

REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "").strip()
CHANNEL_JOIN_URL = os.getenv("CHANNEL_JOIN_URL", "").strip() or (
    f"https://t.me/{REQUIRED_CHANNEL.lstrip('@')}" if REQUIRED_CHANNEL else ""
)

# The channel gate is opt-in. On a fresh deploy the bot is usually NOT an
# admin in the channel yet, so getChatMember fails and every user would be
# locked out. Default it off; turn it on with CHANNEL_GATE_ENABLED=true
# once the bot has been added to the channel as an admin.
CHANNEL_GATE_ENABLED = os.getenv(
    "CHANNEL_GATE_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}

# Admins come only from ADMIN_TELEGRAM_IDS (comma separated). The old
# hardcoded ids were removed; with the env var empty there are no admins.
ADMIN_IDS: set[int] = set()
ADMIN_IDS.update(
    int(x) for x in os.getenv("ADMIN_TELEGRAM_IDS", "").split(",") if x.strip().isdigit()
)

_MAIN_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="Start mining", callback_data="mine_start"),
            InlineKeyboardButton(text="Claim DUST", callback_data="mine_claim"),
        ],
        [InlineKeyboardButton(text="Invite friends", callback_data="ref_info")],
    ]
)

# The Mini App only opens from an HTTPS URL. Set MINIAPP_URL once the app is
# reachable (e.g. https://your-host/app/) and a button appears in /start.
MINIAPP_URL = os.getenv("MINIAPP_URL", "").strip()


def _keyboard_with_miniapp() -> InlineKeyboardMarkup:
    if not MINIAPP_URL.startswith("https://"):
        return _MAIN_KEYBOARD

    from aiogram.types import WebAppInfo

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Open DustFlow app", web_app=WebAppInfo(url=MINIAPP_URL)
                )
            ],
            *[list(row) for row in _MAIN_KEYBOARD.inline_keyboard],
        ]
    )


async def is_channel_member(bot, user_id: int) -> bool:
    """Check channel membership.

    Fails OPEN: if Telegram cannot answer (bot not admin in the channel,
    bad channel id, network error) we log and allow the user through
    instead of locking the whole bot. The gate is a growth mechanic, not
    a security boundary.
    """

    if not REQUIRED_CHANNEL:
        return True

    try:
        member = await bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        return member.status in {"creator", "administrator", "member"} or (
            member.status == "restricted" and getattr(member, "is_member", False)
        )
    except Exception as exc:  # noqa: BLE001 - never lock users out on API errors
        log.warning("Channel membership check failed (%s); allowing user", exc)
        return True


async def channel_gate(message: Message) -> bool:
    if not CHANNEL_GATE_ENABLED:
        return True

    user = message.from_user
    if user is None:
        return False

    if await is_channel_member(message.bot, user.id):
        return True

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Join DustFlow Channel", url=CHANNEL_JOIN_URL)],
            [InlineKeyboardButton(text="I've joined, check again", callback_data="check_channel")],
        ]
    )
    await message.answer(
        "Please join the DustFlow channel before using the bot, "
        "then press the verification button.",
        reply_markup=keyboard,
    )
    return False


router = Router()


# ----------------------------------
# HELPERS
# ----------------------------------

async def bot_username(message: Message) -> str:
    configured = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
    if configured:
        return configured
    me = await message.bot.get_me()
    return me.username or ""


async def referral_link(message: Message, user_id: int) -> str | None:
    username = await bot_username(message)
    if not username:
        return None
    return f"https://t.me/{username}?start=ref_{user_id}"


# ----------------------------------
# MINING ACTIONS (shared by commands and buttons)
# ----------------------------------

async def do_start_mining(message: Message, user_id: int) -> None:
    user = await get_user(user_id)
    if user is None:
        await message.answer("Please send /start first.")
        return

    status = await get_mining_status(user_id)
    if status.get("active"):
        await message.answer(
            "Mining is already running.\n\n"
            f"Accumulated: {status['mined_dust']:.4f} DUST\n"
            f"Rate: {status['mining_rate']:.2f} DUST/hour"
        )
        return

    result = await start_mining(user_id)
    if not result.get("success"):
        await message.answer(result.get("message", "Could not start mining."))
        return

    await message.answer(
        "Mining started.\n\n"
        f"Your rate is {status.get('mining_rate', 0):.2f} DUST per hour "
        "and a cycle runs 24 hours. Use /claim when you come back."
    )


async def do_claim(message: Message, user_id: int) -> None:
    user = await get_user(user_id)
    if user is None:
        await message.answer("Please send /start first.")
        return

    result = await claim_mining(user_id)
    if not result.get("success"):
        await message.answer(
            f"{result.get('message', 'Nothing to claim yet.')}\n\n"
            "Use /mining to see how much has accumulated."
        )
        return

    await message.answer(
        f"Claimed {result['claimed_dust']:.4f} DUST.\n"
        f"New balance: {result['new_balance']:.4f} DUST\n\n"
        "A new 24 hour cycle has started automatically."
    )


# ----------------------------------
# COMMANDS
# ----------------------------------

@router.message(Command("start"))
async def start_command(message: Message):
    telegram_user = message.from_user
    if telegram_user is None:
        return

    user_id = telegram_user.id
    username = telegram_user.username
    referrer_id = None
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_"):
        try:
            referrer_id = int(parts[1][4:])
        except ValueError:
            referrer_id = None

    user = await register_user(
        user_id=user_id,
        username=username,
        referrer_id=referrer_id,
    )

    if user is None:
        await message.answer("Unable to register your account.")
        return

    if not await channel_gate(message):
        return

    await message.answer(
        "Welcome to DustFlow!\n\n"
        f"Your DUST balance: {user['balance']:.4f} DUST\n"
        f"Your level: {user['level']}\n\n"
        "Tap Start mining to begin a 24 hour cycle, then Claim DUST "
        "when it is done.\n\n"
        "Commands: /mining /mine /claim /referral /balance /help",
        reply_markup=_keyboard_with_miniapp(),
    )


@router.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "DustFlow commands\n\n"
        "/mine - start a mining cycle\n"
        "/mining - current mining status\n"
        "/claim - collect mined DUST\n"
        "/balance - your internal DUST balance\n"
        "/referral - your invite link and referrals\n"
        "/vault - next upgrade level and price\n\n"
        "DUST shown in the bot is an internal test balance. "
        "Withdrawals are disabled until payments and custody are reviewed."
    )


@router.message(Command("balance"))
async def balance_command(message: Message):
    telegram_user = message.from_user
    if telegram_user is None:
        return

    if not await channel_gate(message):
        return

    user = await get_user(telegram_user.id)
    if user is None:
        await message.answer("Please use /start first.")
        return

    await message.answer(
        "Your DustFlow balance:\n\n"
        f"{user['balance']:.4f} DUST"
    )


@router.message(Command("mining"))
async def mining_command(message: Message):
    telegram_user = message.from_user
    if telegram_user is None:
        return

    if not await channel_gate(message):
        return

    status = await get_mining_status(telegram_user.id)

    if not status["success"]:
        await message.answer("Please use /start first.")
        return

    if not status["active"]:
        await message.answer(
            "You have no active mining cycle.\n\n"
            "Send /mine to start one now.",
            reply_markup=_MAIN_KEYBOARD,
        )
        return

    cycle_status = (
        "Completed, claim available"
        if status["cycle_complete"]
        else "Active"
    )

    await message.answer(
        "DustFlow Mining Status\n\n"
        f"Level: {status['level']}\n"
        f"Mining rate: {status['mining_rate']:.2f} DUST/hour\n"
        f"Accumulated: {status['mined_dust']:.4f} DUST\n"
        f"Cycle: {cycle_status}\n\n"
        "Send /claim to collect.",
        reply_markup=_MAIN_KEYBOARD,
    )


@router.message(Command("mine", "startmining"))
async def mine_command(message: Message):
    if message.from_user is None:
        return
    if not await channel_gate(message):
        return
    await do_start_mining(message, message.from_user.id)


@router.message(Command("claim"))
async def claim_command(message: Message):
    if message.from_user is None:
        return
    if not await channel_gate(message):
        return
    await do_claim(message, message.from_user.id)


@router.message(Command("referral", "invite", "ref"))
async def referral_command(message: Message):
    telegram_user = message.from_user
    if telegram_user is None:
        return

    if not await channel_gate(message):
        return

    user = await get_user(telegram_user.id)
    if user is None:
        await message.answer("Please use /start first.")
        return

    link = await referral_link(message, telegram_user.id)

    text = (
        "DustFlow referrals\n\n"
        f"Invited by you: {int(user.get('referral_count') or 0)}\n"
    )
    if link:
        text += f"\nYour invite link:\n{link}\n"
    text += (
        "\nAnyone who opens the bot through your link is credited to you "
        "once. Referral rewards are not paid out yet; only the count is tracked."
    )
    await message.answer(text)


@router.message(Command("vault"))
async def vault_command(message: Message):
    telegram_user = message.from_user
    if telegram_user is None:
        return

    if not await channel_gate(message):
        return

    user = await get_user(telegram_user.id)
    if user is None:
        await message.answer("Please use /start first.")
        return

    quote = get_upgrade_quote(int(user["level"]))
    if not quote.get("success"):
        await message.answer(quote.get("message", "No upgrade available."))
        return

    await message.answer(
        "Next vault level\n\n"
        f"Current level: {quote['current_level']}\n"
        f"Next level: {quote['next_level']}\n"
        f"Price: {quote['price_ton']} TON\n"
        f"Mining multiplier: {quote['mining_multiplier']}x\n\n"
        "Upgrades are not purchasable yet. Payments are in test mode "
        "and no funds are requested, transferred, or verified."
    )


# ----------------------------------
# CALLBACK BUTTONS
# ----------------------------------

@router.callback_query(lambda callback: callback.data == "mine_start")
async def mine_start_callback(callback: CallbackQuery):
    await callback.answer()
    if callback.message is not None:
        await do_start_mining(callback.message, callback.from_user.id)


@router.callback_query(lambda callback: callback.data == "mine_claim")
async def mine_claim_callback(callback: CallbackQuery):
    await callback.answer()
    if callback.message is not None:
        await do_claim(callback.message, callback.from_user.id)


@router.callback_query(lambda callback: callback.data == "ref_info")
async def referral_callback(callback: CallbackQuery):
    await callback.answer()
    if callback.message is None:
        return
    user = await get_user(callback.from_user.id)
    if user is None:
        await callback.message.answer("Please send /start first.")
        return
    link = await referral_link(callback.message, callback.from_user.id)
    text = (
        "DustFlow referrals\n\n"
        f"Invited by you: {int(user.get('referral_count') or 0)}\n"
    )
    if link:
        text += f"\nYour invite link:\n{link}\n"
    text += "\nReferral rewards are not paid out yet; only the count is tracked."
    await callback.message.answer(text)


@router.callback_query(lambda callback: callback.data == "check_channel")
async def check_channel_callback(callback: CallbackQuery):
    user = callback.from_user
    if await is_channel_member(callback.bot, user.id):
        await callback.answer("Membership verified!", show_alert=True)
        if callback.message is not None:
            await callback.message.answer(
                "You can now use DustFlow. Send /mine to start mining."
            )
    else:
        await callback.answer(
            "Membership not detected yet. Join the channel first.",
            show_alert=True,
        )


# ----------------------------------
# ADMIN
# ----------------------------------

@router.message(Command("admin"))
async def admin_command(message: Message):
    user = message.from_user
    if user is None or user.id not in ADMIN_IDS:
        await message.answer("You are not authorized to use this command.")
        return
    stats = await get_user_counts()
    await message.answer(
        "DustFlow Admin Dashboard\n\n"
        f"Total users: {stats['total_users']}\n"
        f"Registered in last 7 days: {stats['registered_last_7_days']}\n"
        f"Total internal DUST: {stats['total_internal_dust']:.4f}\n"
        f"Average level: {stats['average_level']}\n\n"
        "Search: /user <Telegram_ID_or_username>\n"
        "Credit: /credit <user_id> <amount> <reason>"
    )


@router.message(Command("user"))
async def admin_user_search(message: Message):
    admin = message.from_user
    if admin is None or admin.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Usage: /user <Telegram_ID_or_username>")
        return
    users = await search_users(parts[1], 20)
    if not users:
        await message.answer("No matching users.")
        return
    lines = [
        f"ID: {u['user_id']} | @{u['username'] or 'no_username'} | "
        f"{u['balance']:.4f} DUST | Level {u['level']}"
        for u in users
    ]
    await message.answer("\n".join(lines))


@router.message(Command("credit"))
async def admin_credit_command(message: Message):
    admin = message.from_user
    if admin is None or admin.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) != 4:
        await message.answer("Usage: /credit <user_id> <amount> <reason>")
        return
    try:
        target_id = int(parts[1])
        amount = float(parts[2])
        reason = parts[3]
        updated = await admin_credit_user(admin.id, target_id, amount, reason)
    except (ValueError, TypeError) as exc:
        await message.answer(f"Credit failed: {exc}")
        return
    await message.answer(
        f"Credited {amount:g} internal DUST to {target_id}.\n"
        f"New balance: {updated['balance']:.4f} DUST.\n"
        "An audit record was saved."
    )


# ----------------------------------
# ADMIN: payment status + broadcast
# ----------------------------------

@router.message(Command("paystatus"))
async def admin_paystatus(message: Message):
    """Show what the payment layer would do, and what is blocking it."""

    from config import payments as payment_config

    user = message.from_user
    if user is None or user.id not in ADMIN_IDS:
        return

    state = payment_config.network_state()
    flags = "\n".join(
        f"  {name}: {'ON' if value else 'off'}"
        for name, value in (
            ("payments", state["payments_enabled"]),
            ("swap credit", state["swap_credit_enabled"]),
            ("wallet proof", state["wallet_proof_enabled"]),
            ("broadcast", state["broadcast_enabled"]),
            ("swap credits withdrawable", state["swap_credits_withdrawable"]),
            ("mainnet allowed", state["mainnet_allowed"]),
        )
    )
    blockers = "\n".join(f"  - {b}" for b in state["blockers"]) or "  none"

    await message.answer(
        "Payment status\n\n"
        f"network: {state['network']} (config says {state['configured_network']})\n"
        f"provider: {state['provider']}\n"
        f"treasury: {state['treasury_address'] or 'not set'}\n"
        f"treasury control confirmed: "
        f"{'yes' if state['treasury_control_confirmed'] else 'no'}\n"
        f"production review approved: "
        f"{'yes' if state['production_review_approved'] else 'no'}\n\n"
        f"flags:\n{flags}\n\nblockers:\n{blockers}"
    )


@router.message(Command("notify"))
async def admin_notify(message: Message):
    """Dry run by default. /notify send <text> only works when the flag is on."""

    import asyncio

    from config import payments as payment_config
    from database.db import get_all_user_ids
    from database.payments_db import record_broadcast

    admin = message.from_user
    if admin is None or admin.id not in ADMIN_IDS:
        return

    body = (message.text or "").partition(" ")[2].strip()
    live = body.lower().startswith("send ")
    if live:
        body = body[5:].strip()

    if not body:
        await message.answer(
            "Usage:\n"
            "/notify <text>       preview (dry run, nothing is sent)\n"
            "/notify send <text>  actually send (needs DUSTFLOW_BROADCAST_ENABLED=true)\n\n"
            f"Broadcast flag: {'on' if payment_config.BROADCAST_ENABLED else 'off'}"
        )
        return

    if len(body) > 3000:
        await message.answer("Message too long (3000 characters max).")
        return

    recipients = await get_all_user_ids()

    if not live or not payment_config.BROADCAST_ENABLED:
        await record_broadcast(
            admin_id=admin.id,
            message=body,
            audience="all",
            dry_run=True,
            status="dry_run",
            recipient_count=len(recipients),
        )
        reason = (
            "dry run (nothing sent)"
            if not live
            else "DUSTFLOW_BROADCAST_ENABLED is off, so nothing was sent"
        )
        await message.answer(
            f"Preview only: {reason}\n"
            f"audience: all registered users ({len(recipients)})\n\n"
            f"{body}"
        )
        return

    sent = 0
    failed = 0
    for user_id in recipients:
        try:
            await message.bot.send_message(user_id, body)
            sent += 1
        except Exception:  # noqa: BLE001 - blocked users are expected
            failed += 1
        await asyncio.sleep(0.05)  # paced to stay under Telegram's per-chat limit

    await record_broadcast(
        admin_id=admin.id,
        message=body,
        audience="all",
        dry_run=False,
        status="sent",
        recipient_count=len(recipients),
    )
    await message.answer(f"Broadcast finished: {sent} sent, {failed} failed.")
