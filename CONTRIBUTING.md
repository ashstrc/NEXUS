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

For dashboard development, keep the API available on 8766 and run `npm run dev` in `web/` with port 3001 free. Vite proxies the same readiness path. For a development-only port change, pass `-- --port <port>` to `npm run dev`. Compose port changes are configured independently in `.env`.

## Verification

Run the unit suites, static checks and build commands in [README.md](README.md). The backend tests exercise endpoint contracts, probe cancellation, redaction and validation. The frontend tests exercise loading, ready, dependency unavailable, and unreachable states against controlled responses.

The Compose smoke test builds the images, checks topology and non-root process identities, exercises real password authentication, stops and restores both dependencies, verifies the same-origin proxy, and checks that the Alembic revision and writes to both datastores survive a full container recreation. The stop checks use a three-second client deadline. The script removes its own randomly named project and volumes. Unit and smoke checks cover local M0 behavior. Browser compatibility across platforms, datastore crash consistency, load, and future workflow semantics are outside that coverage.

`docker compose config` can print interpolated credentials. Use `docker compose config --quiet` for validation. Do not attach `.env`, raw container inspections, or expanded Compose configuration to reports. Keep build and test logs free of credentials.

## Migrations

Create schema changes with a new Alembic revision and exercise it on a disposable database. The migration container runs `alembic upgrade head` before API startup. Revision `0001_baseline` establishes Alembic's version table. The PostgreSQL initialization script runs only on a fresh volume and creates the application role and database.
