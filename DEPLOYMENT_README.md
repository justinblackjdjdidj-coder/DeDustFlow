# DustFlow deployment preparation

This safe source bundle excludes your actual `.env` and `database/aetheris.db`. Keep both local, back them up securely, and do not commit secrets.

## Deployment
1. Deploy this project as one long-running service with `python -m app.main` (Telegram polling + FastAPI). The API reads the host's `PORT` and binds to `0.0.0.0`.
2. Configure `BOT_TOKEN`, `BOT_USERNAME`, and `MINIAPP_ORIGINS` as host environment variables.
3. Attach a persistent volume and set the hosting variable `DUSTFLOW_DATABASE_PATH` to a file inside it (for example `/data/aetheris.db`). Migrate your existing DB only after backing it up and following your host's secure transfer procedure.
4. Once the host provides an HTTPS API URL, put it in `miniapp/config.js` as `window.DUSTFLOW_API_BASE`, then redeploy the Cloudflare frontend.
5. Keep the Telegram menu button pointed at the current Cloudflare Mini App URL and test `/health` plus authenticated account loading.

## Implemented boundaries
- Market data and swap quote are read-only; quote is a spot-price estimate, not a router quote.
- Test payment intents are database records only (`test_only`); no funds are requested, sent, or verified.
- Withdrawal creates a request/reserves internal balance; it is not a payout.
- TON Connect stores a public wallet address; it does not prove ownership or request recovery phrases.
- Referral link/count display is present, but attribution/reward calculation is not implemented.

This build must not be used to operate live crypto swaps, payments, or payouts. A real financial launch needs adult oversight, compliance review, transaction verification, and independent security review.


## Updated channel and admin configuration

Set these environment variables in the hosting dashboard (do not commit `.env`):

- `BOT_TOKEN`: a newly rotated Telegram bot token.
- `ADMIN_TELEGRAM_IDS=7720120426,8840647025`
- `REQUIRED_CHANNEL=@DEDUSTFLOWofficialchannel`
- `CHANNEL_JOIN_URL=https://t.me/DEDUSTFLOWofficialchannel`
- `MINIAPP_ORIGINS=https://shy-feather-b352.dustflow.workers.dev`
- `DUSTFLOW_DATABASE_PATH`: point this at persistent disk storage.

The bot must remain an administrator of the required channel so Telegram's
`getChatMember` check can work. Channel membership is enforced by the API for
authenticated Mini App operations and by the bot's `/start`, `/balance`, and
`/mining` commands.

## Admin commands

- `/admin` — dashboard counts.
- `/user <Telegram ID or username>` — search registered users.
- `/credit <user_id> <amount> <reason>` — add internal in-app DUST.
  Every adjustment is written to `admin_audit` and the transaction ledger.

Admin API routes (Telegram Mini App signed init data required):
- `GET /api/admin/dashboard`
- `GET /api/admin/users?q=<id-or-username>`
- `POST /api/admin/users/credit` with `{"user_id":123,"amount":50,"reason":"..."}`
- `GET /api/admin/audit`

## Payment safety

Payment intents and swap quotes remain informational/test-only. No live
cryptocurrency is transferred, and internal balance credits are not on-chain
DUST. Do not treat a wallet connection or UI approval as proof of payment.

## Important

The previously uploaded archive contained a real `.env`. It has been excluded
from this updated archive. Rotate the old bot token in BotFather and use the
replacement only as a private hosting environment variable.


## Channel prompt and administrator broadcasts

The Mini App checks membership in the configured `REQUIRED_CHANNEL` when it opens.
Users who are not members see a join prompt and can re-check after joining. The bot
must be an administrator of the channel for Telegram membership checks to work.

Administrator broadcasts are available through the bot:
- `/notify <message>` previews a broadcast without sending it.
- `/notify send <message>` sends to registered bot users only when
  `DUSTFLOW_BROADCAST_ENABLED=true` is configured.

Keep broadcasts relevant and send only service announcements to users who have
started the bot. The broadcast feature remains disabled by default.
