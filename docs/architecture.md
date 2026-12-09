# M0 architecture

NEXUS is a local-first distributed workflow execution engine. M0 establishes the service topology and operational entry points. The API exposes process liveness, dependency readiness, and static version metadata. The dashboard reports readiness against the live API. PostgreSQL holds authoritative persistent state. Redis provides authenticated connectivity for future stream-based notifications.

## Startup and recovery

`config` validates the three generated passwords before the datastores start. PostgreSQL initializes the `nexus` database and its non-superuser owner on a fresh volume. PostgreSQL and Redis report healthy only after an authenticated query or ping. The migration container acquires a transaction-scoped advisory lock and applies the versioned baseline before the API starts. Docker health checks have bounded retries and migration startup is limited to 30 seconds. The web container starts after the API passes liveness.

Readiness sends fresh probes per request. A failure yields a small 503 response while liveness continues reporting process health. A recovered dependency can pass the next probe without an API restart. The readiness check confirms authentication and a trivial round trip. It does not check Redis persistence, assert schema compatibility, or measure scheduler progress. Initial migration success is an independent startup requirement. `NEXUS_PROBE_TIMEOUT` allows 0.1–5 seconds per parallel probe.

PostgreSQL and Redis use named volumes. Redis enables AOF for local persistence, with its default every-second fsync. An abrupt crash can lose recent Redis writes. Redis is outside the future correctness boundary. A clean shutdown and volume reuse are covered by the smoke test.

## Local trust and deployment limits

The host-facing IPv4 addresses are loopback. The API validates its Host header and the dashboard serves only the local Host names. CORS is disabled and the production proxy exposes only the readiness path. The API, dashboard, and Redis processes run as non-root and drop all Linux capabilities. PostgreSQL’s standard image briefly uses root during volume setup, then runs the database as the `postgres` user. Only the PostgreSQL container and preflight receive the bootstrap credential. The migration and API share the non-superuser database owner for this baseline.

Datastore credentials are environment variables in local containers. The generated file is mode 0600 and excluded from version control and build contexts. Treat the host, Docker daemon, and people with local port access as trusted. The design has no application-level login or TLS. Local processes can call the read-only endpoints, and Docker operators can read credentials and persistent data. The same-origin proxy and Host checks narrow browser access but do not establish user identity. Image digests and dependency locks require deliberate security updates.

## Future module boundaries

| Boundary | Responsibility |
| --- | --- |
| Control plane | Validate request shape and expose workflow definitions and run status in later milestones. |
| Scheduler | Validate immutable versioned DAGs, resolve prerequisites from durable state, and release eligible tasks. |
| Worker | Claim durable attempts using leases and fencing, run named allowlisted deterministic handlers, and commit results through fenced transitions. |
| PostgreSQL | Authoritative definitions, run state, and task attempts. |
| Redis Streams | Best-effort wake-up hints. Lost or duplicate notifications must be recoverable from PostgreSQL. |

Future delivery is at-least-once. Handlers must be idempotent and stale workers must be fenced from committing state changes. The planned execution model limits work to explicit deterministic handlers. Arbitrary shell commands, user-supplied code, outbound calls, and plugins are outside M0.
