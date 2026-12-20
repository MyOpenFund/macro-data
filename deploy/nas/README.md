# Running the macro-data daily job (Docker Compose / Dockge)

One container runs `macro-data daily --write` on a cron (default 06:45 Europe/Paris) next to an
open-data-store stack, on its Docker network. Order matters the first time:

1. **Store stack first** (open-data-store `deploy/nas`): set
   `OPEN_DATA_STORE_EXTRA_PACKAGES=git+https://github.com/MyOpenFund/macro-data@<commit>` — the
   same commit as this image — and start it: `install` then lists the macro contracts. Approve
   them (`OPEN_DATA_STORE_APPROVE=macro_series:1 macro_observations:1 macro_releases:1
   macro_surprises:1 macro_fetch_log:1 sources:1`, with `OPEN_DATA_STORE_APPROVED_BY`) and start
   it again. Never let macro batches land before the contracts are known and approved.
2. Copy `.env.example` to `.env` next to `compose.yaml` and fill it (directories, the store's
   catalogue database and publisher password, `FRED_API_KEY`, optional `MACRO_DATA_CONTACT_EMAIL`
   for the BLS calendar and `NTFY_URL`).
3. `docker compose up -d` (Dockge: Démarrer). Check the configuration in the container's
   terminal: `macro-data daily --check`.
4. **First load from the Mac**, not here: the ALFRED backfill (`macro-data backfill --source
   alfred --write`), the Treasury years 1990–today (`fetch --source treasury --keys …`), the
   Eurostat release feed pages and the Atlanta Fed GDPNow workbook go into the archive, then
   `build --write` lands batches that `push_landing.py` copies to the store's landing.
   Compute surprises after the backfill (`macro-data surprises --write`).

Each run: fetch → build → landing → publish (after a `pg_dump` to `/data/backups`) → surprises →
verdict. The report JSON is in `<PRIVATE_HOST_DIR>/reports`; exit code 0 ok, 3 degraded, 1 error;
ntfy on degraded or error. When this image moves to a new commit whose contracts changed, move
the store stack's `OPEN_DATA_STORE_EXTRA_PACKAGES` pin in the same step.
