# ADR 0001 · Local-first foundation

**Status** Accepted for M0.

## Context

A workflow engine needs a durable correctness boundary and a repeatable local development environment before the scheduler and workers can be evaluated. The first target is a single operator on a trusted machine.

## Decision

Use FastAPI on Python 3.12, PostgreSQL for authoritative state, Redis for a future notification stream, and React/TypeScript with Vite for the dashboard. Use Docker Compose for local orchestration. Ship a versioned Alembic baseline so subsequent schema changes run before API startup. Place the datastores on an internal Docker network. Publish API and web to loopback on 8766 and 3001 to coexist with TraceForce. Use a same-origin, read-only readiness proxy.

Keep the readiness response to a combined status and two component states. Real authenticated queries gate readiness. Separate liveness allows the operator to distinguish a reachable API from a stack that currently cannot use a datastore.

## Consequences

A fresh clone needs Docker and one-time credential generation. Containers can be recreated using their named volumes. Redis hints may be delayed, lost, or duplicated. Later scheduler and worker logic must derive eligibility and attempt ownership from PostgreSQL and tolerate repeated delivery. The first milestone supplies a local trust boundary. Multi-tenant isolation and public deployment would require separate access, transport, and operational controls.
