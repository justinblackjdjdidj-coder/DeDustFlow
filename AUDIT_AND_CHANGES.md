# DustFlow audit: the archive you sent, and what this build changes

This document covers the Google Drive archive (DustFlow.zip, 33,964,506 bytes,
sha256 `82faab5a...7dec7`, 7,025 entries) and the version in this folder, which
is that archive with the live payment wiring completed.

Everything below was read out of the actual files, not assumed.

## 1. What the archive you sent actually is

The zip is your Windows working folder, not a source export:

* `DustFlow/.venv/` (about 6,900 of the 7,025 entries) is your Windows Python
  3.14 virtual environment.
* `DustFlow/.env` contains a **real bot token**, your admin Telegram IDs, the
  channel join URL and your treasury address. Because the file left your machine,
  treat that token as public: revoke it in @BotFather and put the new one only in
  your own environment settings.
* `DustFlow/database/DustFlow.db` is a live database (2 users, no transactions
  yet). It also carries the new payment tables, so the schema had moved ahead of
  the code.
* 52 project source files, plus `PATCH_NOTES.md`, `DUSTFLOW_PAYMENTS_GUIDE.md`,
  `DEPLOYMENT_README.md`.

The build shipped with every money flag off. `DUSTFLOW_TON_PAYMENTS_ENABLED`,
`DUSTFLOW_SWAP_CREDIT_ENABLED` and `DUSTFLOW_WALLET_PROOF_ENABLED` are all
`false`, provider `disabled`, network `testnet`. That part was correct.

## 2. What worked, what did not

Working in the archive: users, mining (start / claim / status), referral
attribution and counts, DUST balance ledger, transactions history, withdrawal
requests (record only, status stays manual), admin dashboard / user search /
manual credit / audit log, Telegram init-data auth, channel gate, broadcast
handler, TON Connect connect + disconnect in the Mini App, the money-free
`/api/swap/quote` preview, static Mini App served by the same FastAPI app.

Present but **unreachable**: `app/payments_service.py` (665 lines),
`app/ton/verify.py`, `provider.py`, `wallet_proof.py`, `app/swap.py`,
`database/payments_db.py`, `config/payments.py` and the payment tables in the DB
were complete, but nothing imported them. There was no route, no bot command and
no UI path to them. The Mini App's upgrade button posted to
`/api/payments/test-intent`, a record that explicitly credits nothing, and said
so on screen.

Missing outright: the HTTP surface for paying (upgrade invoice, invoice check,
swap quote / invoice / check, wallet ton_proof), the `cryptography` dependency
that wallet-proof needs (it fails soft with "not installed"), and any front end
for paying.

## 3. What this build changes

* Eight live routes in `app/api.py`, all Telegram-authenticated, each one calling
  the existing engine: `POST /api/payments/upgrade/invoice`,
  `POST /api/payments/upgrade/check`, `POST /api/payments/swap/quote`,
  `POST /api/payments/swap/invoice`, `POST /api/payments/swap/check`,
  `GET /api/payments/swap/status`, `POST /api/wallet/challenge`,
  `POST /api/wallet/proof`, plus `GET /api/payments/network` (public, read-only:
  network, treasury, provider and the exact list of blockers) and
  `GET /api/wallet/proof/status`.
* Refusals are `409` with a machine-readable `code` (`payments_disabled`,
  `no_treasury`, `amount_too_small`, ...). A misconfigured server never returns a
  credit and never returns a 500 stack trace.
* Mini App: the upgrade and swap buttons now create a real invoice when the
  server says payments are on, showing the exact amount, treasury address and
  memo with copy buttons, plus an "I've sent it" button that calls the check
  route and refreshes the balance. With payments off they show the old preview
  and name the blocker. `apiRequest` now carries `detail.code` instead of
  turning it into `[object Object]`.
* `cryptography>=42,<46` added to `requirements.txt`. Without it the wallet
  proof path silently degraded.
* Tests: `api_routes_scenarios_test.py` plus the `tests/test_api_payment_routes.py`
  wrapper. Suite is 23 passing: 21 smoke, the guarded payment scenarios and the
  new route scenarios. The route scenarios assert the shipped defaults refuse
  every money route, that a flag without a confirmed treasury still refuses, that
  mainnet needs two separate approvals, and that a fully configured build returns
  a payable invoice and credits nothing before payment.
* `.env.example` added with all 40 keys and no values. `.env` and the database
  are not in this folder.

## 4. The contradiction in your master prompt

Section 10 says keep all live financial functionality disabled. The final
objective says enable all of it. Both cannot be the spec, so this build does the
thing that satisfies both readings: the code path is live and complete, and the
switch is off until you set it. Nothing here is stubbed, and nothing here can
spend on its own.

What is still deliberately not automatic, and why:

1. **Payouts.** Withdrawals stay request-only with an admin approval. The bot
   never signs or broadcasts a transfer; only the indexer is read.
2. **Mainnet.** Two independent env approvals are required
   (`DUSTFLOW_ALLOW_MAINNET` and `DUSTFLOW_PRODUCTION_REVIEW_APPROVED`), so a
   single typo cannot point the app at real money.
3. **One-tap wallet payment.** The invoice is matched by an on-chain comment, and
   a TON Connect `sendTransaction` needs that comment encoded as a cell BOC. This
   build asks the user to send from their wallet with the memo instead of
   shipping a BOC encoder nothing could test here. That is the one remaining
   convenience step, not a functional gap.

## 5. Before you go live

1. Revoke the bot token that was in the archive; set the new one only in your
   private environment.
2. Set `DUSTFLOW_QUOTE_SECRET` to a long random string. Swaps cannot start
   without it, by design.
3. Point `DUSTFLOW_TREASURY_ADDRESS` at the wallet you control, and only then set
   `DUSTFLOW_TREASURY_ADDRESS_CONTROLLED=true`. The app refuses otherwise, even
   with payments enabled.
4. Choose `DUSTFLOW_PAYMENT_PROVIDER=toncenter` and add a TON Center API key, or
   keep `fixture` for a dry run against the bundled fixtures.
5. Prove one small testnet payment end to end before touching mainnet. The
   amount, the memo and the confirmations all have to line up: default match mode
   is exact with `DUSTFLOW_MAX_OVERPAY_NANOTON=0`.
6. Only then set the two mainnet approvals and flip
   `DUSTFLOW_TON_PAYMENTS_ENABLED`.

Nothing in this folder deploys anything or moves a coin. The database and `.env`
are excluded on purpose, so the app starts against a fresh database until you
provide your own path.
