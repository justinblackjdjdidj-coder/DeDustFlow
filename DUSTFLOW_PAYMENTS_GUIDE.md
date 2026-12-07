# DustFlow v2 guarded payments: how to run it

This tree is a copy of `DustFlow_work` with a payment layer added. Nothing in it
is live, and every money-facing path is off until you turn it on.

Read this first: no function in this repo signs, sends, or broadcasts a
transaction. The TON layer is read and verify only.

## What is in the tree

| file | what it does |
| --- | --- |
| `config/payments.py` | every flag, default off; network/treasury blockers; readiness gates |
| `database/migrations.py` | versioned, additive migrations 1 and 2 |
| `database/payments_db.py` | invoices, idempotent credits, quotes, challenges, proofs, audit, broadcasts |
| `app/ton/address.py` | TON address parse/normalize (stdlib, no deps) |
| `app/ton/provider.py` | read-only providers: `disabled`, `fixture`, `toncenter` |
| `app/ton/verify.py` | transfer to invoice matching, reason codes |
| `app/ton/wallet_proof.py` | ton_proof digest + Ed25519 verification |
| `app/swap.py` | signed, expiring swap quotes; no AMM/router call |
| `app/payments_service.py` | orchestration: read first, then write money |
| `bot/handlers.py` | `/paystatus`, `/notify` (dry run by default) |
| `tests/test_payments_guarded.py` | runs the guarded scenarios in a subprocess |
| `payments_scenarios_test.py` | the scenarios themselves (10 of them) |

## Install and run

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill it in; .env is gitignored and never shipped
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

The migrations run inside `initialize_db()` on startup, in `BEGIN IMMEDIATE`
with rollback, and are recorded in `schema_migrations`. They are additive: a
live `users` table keeps its balances, and `locked_balance` is only ever
mirrored from a credit, never re-derived.

## Tests

```
pytest -q
```

That is 22 tests: 21 from the original project plus one that shells out to
`payments_scenarios_test.py`, which runs 10 guarded payment scenarios on temp
databases with stub providers. The scenarios are in their own file because they
deliberately reload `app`/`config`/`database` to pick up a fresh env; doing that
inside the main pytest process would hand other tests a stale database path.

## Turning a stage on, in order

1. Settle the address question below. Until then stop here.
2. `DUSTFLOW_PAYMENT_PROVIDER=fixture`, `DUSTFLOW_TON_PAYMENTS_ENABLED=true`;
   create invoices and run verification against recorded fixtures only.
3. `DUSTFLOW_PAYMENT_PROVIDER=toncenter` with a key, still on testnet: the
   reader now sees real testnet transfers, still verifies only, still sends
   nothing.
4. `DUSTFLOW_WALLET_PROOF_ENABLED=true` once `DUSTFLOW_WALLET_PROOF_DOMAIN` is
   the real Mini App domain.
5. `DUSTFLOW_SWAP_CREDIT_ENABLED=true` with `DUSTFLOW_QUOTE_SECRET` set.
6. `DUSTFLOW_BROADCAST_ENABLED=true` only when you want `/notify send` to reach
   real users; without it every `/notify` is a dry run that records a row.

`/paystatus` in the bot prints the current flags, the network, the treasury and
every blocker.

## The address / network mismatch, and why nothing is switched on

`UQAqkOjP11qGC2tXGlRnIzPJB6WWjhMTiOQYFYoSftw2NYYC` is a mainnet address. This
project declares testnet. TON user-friendly addresses carry no network marker at
all, so a wrong pair is silent: you would publish a testnet invoice pointing at
a mainnet wallet and nothing would ever arrive.

So:

- `DUSTFLOW_PAYMENT_NETWORK` stays `testnet` and payments stay refused until the
  two agree.
- A mainnet run needs **both** `DUSTFLOW_ALLOW_MAINNET=true` and
  `DUSTFLOW_PRODUCTION_REVIEW_APPROVED=true`, plus
  `DUSTFLOW_TREASURY_ADDRESS_CONTROLLED=true`. Any one missing keeps every
  payment path closed, and `/paystatus` lists which one.
- The production review is a human artefact: who reviewed, when, what was
  tested, what residual risk was accepted, ideally with the testnet run that
  preceded it. **This repository does not contain that review and the code does
  not write it.** Setting the flag without the review is lying to yourself in an
  env var.
- `DUSTFLOW_TREASURY_ADDRESS_CONTROLLED` is not a formality. Your address sets
  the destination; it does not prove you hold the key. Prove it with a signed
  message from the wallet (and, for mainnet, a small self-transfer you can see
  in the explorer) before you set it.

## Payment matching: what it enforces, and what it cannot

An incoming transfer is accepted only when **all** of these hold:

- destination equals the treasury address, normalized (workchain + 256-bit id);
- the transaction comment equals that invoice's memo, and the memo is unique per
  invoice (`DF-UP-…` / `DF-SWAP-…`);
- the amount matches per `DUSTFLOW_AMOUNT_MATCH_MODE` (`exact` default; `at_least`
  allows a bounded overpay, never an underpay);
- the transaction is not aborted, is successful, and has at least
  `DUSTFLOW_MIN_CONFIRMATIONS`;
- the invoice is still pending and not expired;
- the `tx_hash` has not been credited before (`ton_payments.tx_hash` is UNIQUE,
  so one transfer can never be counted twice).

What it cannot do, and what you must handle operationally:

- **Memo spoofing.** Anyone can send TON to your address with a comment that
  looks like a payment. Matching proves the memo, the amount and the destination
  match an invoice you issued; it does not prove the sender is the user who
  asked for that invoice. Credits are always made against the invoice that
  carries the memo, so the exposure is a third party paying for someone else's
  invoice or confusing support, not double credit. Do not "refund" a payment
  from chat alone: reconcile against invoice and tx hash.
- **Comment truncation.** A wallet that truncates or strips the comment produces
  a transfer that will never match. Support needs the tx hash, not a screenshot.
- **Refunds.** There is no refund path in code. Handle them manually, and note
  them in the audit log.
- **Clock and rate drift.** Quotes expire (`DUSTFLOW_QUOTE_TTL_SECONDS`); a
  payment that lands after expiry is not credited and needs manual handling.

## Swap purchases (stage 4), and what they are not

A swap purchase credits **in-app DUST into the existing mining balance**. There
is no on-chain DUST payout anywhere in this code. With
`DUSTFLOW_SWAP_CREDITS_WITHDRAWABLE=false` (the default) the credited amount is
also mirrored into `users.locked_balance`, which keeps it inside the mining
balance but out of withdrawal.

Quotes are server-signed (HMAC over the quote fields with
`DUSTFLOW_QUOTE_SECRET`), short-lived, and re-verified when the payment is
credited. The DUST/TON rate comes from the market endpoint unless
`DUSTFLOW_DUST_TON_PRICE_OVERRIDE` is set, in which case the override wins and
no external price call happens at all.

## Known gaps in this build

- Wallet proof follows the published TON Connect digest and is covered by unit
  tests against generated keys, but it has **not** been exercised against a real
  wallet app in this environment. Treat stage 2 as unproven until one real
  connect+prove round succeeds on testnet.
- The `/notify` sender is sequential with a small delay; fine for a few thousand
  users, not a queue. There is no retry and no per-failure record beyond counts.
- Admin auth is Telegram id membership in `ADMIN_TELEGRAM_IDS`. There is no
  second factor and no per-action confirmation for broadcast.
- No webhook for pushes to the Mini App when a credit lands; the client polls.
- Withdrawals remain manual, as before. Nothing here automates a payout.
