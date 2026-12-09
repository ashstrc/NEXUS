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

Run the unit suites, static checks and build commands in [README.md](README.md). `bash scripts/test_postgres.sh` creates a disposable PostgreSQL container with a random loopback port and runs the integration suite against the fresh Alembic head. It covers concurrent versions and idempotency, rollback at insert and commit, version immutability, bounded reads and execution with Redis absent.

The Compose smoke test retains the M0 topology, privilege, authentication, liveness and readiness checks. It first applies the M0 baseline, then upgrades to M1 with a marker in the same PostgreSQL volume. It checks same-origin reads, blocked mutations at the proxy, execution during a Redis outage, and durable results after a full recreation. Both shell scripts clean up their own disposable Docker resources.

For a targeted browser check after running the synthetic examples, inspect both versions, confirm `source, left, right, join` in task order, and view the failed run. Check that the dependency list and error codes are readable and that readiness is still visible. Cross-browser compatibility, load and database crash recovery are outside this suite.

`docker compose config` can print interpolated credentials. Use `docker compose config --quiet` for validation. Do not attach `.env`, raw container inspections, or expanded Compose configuration to reports. Keep build and test logs free of credentials.

## Migrations

Create schema changes with a new Alembic revision and exercise it on a disposable database. The migration container runs `alembic upgrade head` before API startup. Revision `0001_baseline` establishes Alembic's version table. Revision `0002_workflows` adds M1 tables without changing the baseline. The PostgreSQL initialization script runs only on a fresh volume and creates the application role and database.
