# Contributing to NEXUS

Use a feature branch and open a pull request to `main`. Include the verification commands and results, any untested cases, and an issue link.

## Toolchain

| Tool | Version used |
| --- | --- |
| Python | 3.12.14 (`.python-version`) |
| uv | 0.13.9 |
| Node.js | 24.22.3 (`web/.node-version`) |
| npm | 11.x (verified with 11.19.1) |
| Docker Engine | 28 or later |
| Docker Compose | v2.24 or later |

Use `uv sync --locked` and `npm ci` for normal development and CI. When intentionally changing Python dependencies, update `pyproject.toml` and run `uv lock`. Change web dependencies with npm and commit `web/package-lock.json` with `web/package.json`. Both lockfiles pin resolved artifacts. Upgrade image digests and GitHub Action commit pins after reviewing their upstream changes.

For dashboard development, keep the API available on 8766 and run `npm run dev` in `web/` with port 3001 free. Vite proxies readiness and the same explicit workflow and run read paths as Nginx. For a development-only port change, pass `-- --port <port>` to `npm run dev`. Compose port changes are configured independently in `.env`.

## Verification

Run the unit suites, static checks and build commands in [README.md](README.md). `bash scripts/test_postgres.sh` creates disposable PostgreSQL and Redis containers on random loopback ports and runs integration tests against the fresh Alembic head. It covers concurrent versions and idempotency, rollback at insert and commit, version immutability, bounded reads, Redis loss and reconnection, and execution with Redis absent. It observes overlapping claims across two worker subprocesses and checks graceful shutdown, an interrupted worker and scheduler restart.

The Compose smoke test retains the M0 topology, privilege, authentication, liveness and readiness checks. It populates M1 and M2 history and upgrades the same volume to M3. It verifies terminal M2 snapshots, default-policy replay, recovered legacy ownership and attempt persistence after recreation. It checks same-origin reads, blocked mutations at the proxy, execution during a Redis outage, and durable results after a full recreation. Both shell scripts clean up their own disposable Docker resources.

For a targeted browser check after running the synthetic examples, inspect both versions, confirm `source, left, right, join` in task order, and view the failed run. Check that the dependency list and error codes are readable and that readiness is still visible. Cross-browser compatibility, load and database crash recovery are outside this suite.

`docker compose config` can print interpolated credentials. Use `docker compose config --quiet` for validation. Do not attach `.env`, raw container inspections, or expanded Compose configuration to reports. Keep build and test logs free of credentials.

## Migrations

Create schema changes with a new Alembic revision and exercise it on a disposable database. The migration container runs `alembic upgrade head` before API startup. Revision `0001_baseline` establishes Alembic's version table. Revision `0002_workflows` adds M1 tables without changing the baseline. The PostgreSQL initialization script runs only on a fresh volume and creates the application role and database.


## Chromium workspace checks

The Vite development proxy supplies real API reads. Use the Compose workspace for browser validation and write actions. After `npm ci` in `web/`, install the pinned Playwright Chromium revision with `npm exec -- playwright install --only-shell chromium`. From the root run `NEXUS_SMOKE_BROWSER=1 bash scripts/smoke.sh` to exercise the isolated production topology.
