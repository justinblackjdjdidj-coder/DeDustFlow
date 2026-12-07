# DustFlow patch notes

This patch builds on the project source provided in `AET.zip`.

## Added / updated
- Python API now binds to `0.0.0.0` and reads `PORT` for hosted deployments.
- SQLite path can be configured through `DUSTFLOW_DATABASE_PATH`; migrations create the test-payment-intent table without deleting existing user tables.
- Frontend API base is controlled by `miniapp/config.js` (local default remains localhost).
- Added authenticated endpoints for vault quotes, referral link/count, transactions, withdrawal history, spot-price swap previews, and test-only upgrade payment intents.
- Added a test-only payment-record button, swap-quote UI, withdrawal request form, referral share link, and ledger-history button.
- Referral deep-link attribution is counted once when a new user registers through `/start ref_<id>` or a signed Mini App `start_param`; no token/cash rewards are credited.
- Added optional admin-only withdrawal queue/review endpoints and an admin Telegram notification on new request. Rejection refunds the reserved in-app balance; review never sends a payout.
- Added deployment templates and environment example.

## Important
- `AET.zip` supplied by the user contained a real `.env` and SQLite database. This patched archive deliberately excludes both. Keep your original files and database backup safe.
- All payment intents are marked `test_only`. The swap quote is a spot-price estimate, not a router quote. No on-chain swap, TON payment, or payout is implemented.
- Source files passed Python AST syntax validation and JavaScript `node --check`. Dependencies were not installed in this sandbox, so a full runtime/integration test was not possible here.
