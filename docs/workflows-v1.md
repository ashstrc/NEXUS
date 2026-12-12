# Workflow contract v1

Use synthetic data in definitions, handler outputs, and idempotency keys. These are local records stored in PostgreSQL and visible to an operator through the API or dashboard.

## Definition and limits

Send a JSON object containing exactly `schema_version` (integer `1`), `name`, and `tasks`. Each task contains exactly `id`, `depends_on` (include `[]` for a root), and `handler`. The schema describes the object structure and field types. Graph and transport rules below apply in addition to the schema. [JSON Schema](workflow-schema-v1.json)

| Limit | Rule |
| --- | --- |
| Body | 65,536 bytes, measured as the app streams the body. The dashboard proxy uses the same 64 KiB limit. |
| Encoding | UTF-8 JSON with unique object keys at every depth. Duplicate keys are rejected after escape decoding. Strings exclude NUL and unpaired surrogates. Compressed bodies are rejected. |
| JSON values | Maximum depth 24, counting the root as 1. At most 128 items per array or keys per object and 8,192 total values, including containers. Strings and keys have at most 2,048 Unicode code points. JSON numbers must be finite with magnitude at most 9,007,199,254,740,991. Fractional numbers use binary64 precision. |
| IDs | Workflow names and task IDs match `[a-z][a-z0-9_-]{0,63}`. Task IDs are unique within a version. |
| Graph | 1–64 tasks, no more than 16 distinct dependencies per task, and at most 256 edges. All dependencies name another task in the same version. Forward references and disconnected components are valid. Self-dependencies and cycles are rejected. |
| Output | Each successful task emits at most 8,192 bytes of canonical UTF-8 JSON and follows the JSON value limits above, measured from the output root. Crossing an output limit marks the task failed with `result_limit`. |

The engine uses iterative Kahn topological sorting with a min-heap of ready task IDs, ordered by ASCII lexicographic order. If several tasks are ready after a step, the smallest ID runs next. Each edge is processed once. The input order of tasks or dependency lists has no effect on the resulting order.

### Handlers

| `handler` object | Behavior |
| --- | --- |
| `{"type":"constant","value":null}` | Return any supplied bounded JSON value, including JSON null. |
| `{"type":"add","values":[1,-2]}` | Sum 1–16 JSON integers in the inclusive range −1,000,000 to 1,000,000. Booleans, strings and floats are rejected as operands. |
| `{"type":"collect","task_ids":["parent"]}` | Return an object keyed by the explicitly requested 1–16 distinct **direct** dependency IDs, with their successful outputs as values. All declared dependencies still gate execution. |
| `{"type":"fail"}` | Fail with the fixed code `synthetic_failure`. |

The allowlist operates on JSON and integer values in memory. Handler configuration cannot access the environment, clock, randomness, filesystem, network, shell, imports or user-supplied code.

## Local API

The API base is `http://127.0.0.1:8766`. POST requests require `Content-Type: application/json` with optional UTF-8 charset. Browser requests with an Origin must match the request scheme and local Host including any explicit port. When supplied, `Sec-Fetch-Site` must be `same-origin` or `none`. CLI requests can omit browser headers. The dashboard on port 3001 exposes only the explicit read routes below under `/api/v1`, along with M0 readiness at `/api/readyz`.

| Request | Success response |
| --- | --- |
| `POST /v1/workflows` | 201 and the first version snapshot. Creates a workflow with a unique immutable name and version number 1 in one transaction. |
| `GET /v1/workflows` | 200 and a page of workflow metadata. |
| `GET /v1/workflows/{workflow_id}` | 200 and workflow metadata `id`, `name`, `latest_version`, `created_at`. |
| `POST /v1/workflows/{workflow_id}/versions` | 201 and a new snapshot of the supplied full definition. Its name must match the workflow. Identical content creates a distinct new version. |
| `GET /v1/workflows/{workflow_id}/versions` | 200 and a page of version metadata `id`, `workflow_id`, `version`, `definition_hash`, `created_at`. |
| `GET /v1/workflows/{workflow_id}/versions/{number}` | 200 and the immutable snapshot, including metadata above, `definition` and `task_order`. |
| `POST /v1/runs` | 201 for a newly persisted run, 200 for a replay. Requires the `Idempotency-Key` header and the object `{"version_id":"<version UUID>"}`. Both responses include all task results. |
| `GET /v1/runs` | 200 and a page of run metadata `id`, `version_id`, `status`, `started_at`, `finished_at`. |
| `GET /v1/runs/{run_id}` | 200 and run metadata plus ordered `tasks`. Each entry provides `task_id`, zero-based `position`, `depends_on`, `status`, `output`, and `error_code`. |

Workflow, version and run IDs are UUIDs. Accept the canonical hyphenated spelling in either case. Timestamps are UTC ISO 8601. Creates and submission replays carry a relative `Location` for the version or run. Each paginated response has `items` and `next_cursor`. Use `?limit=20` (default, allowed range 1–50) and pass the returned value as `cursor` to continue exclusively. Workflow and run pages traverse ascending UUIDs. Version pages traverse descending integer versions. Pages are keyset reads of current committed history. New inserts behind a cursor may require starting a fresh traversal. A run's complete task list is bounded at 64 and returned in one response.

The version hash is lowercase SHA-256 of the compact UTF-8 JSON with sorted object keys, tasks sorted by ID, and sorted dependency and collection ID lists. Other arrays keep their input order. The hash supports content comparison. IDs and version numbers establish identity. The hash is neither a signature nor a standard cross-implementation JSON canonicalization protocol.

### Error contract

Versioned request validation and storage errors return only `{"error":"<code>"}`. The HTTP server and proxy may return their own status responses for invalid protocol, Host, route or method.

| HTTP | Codes |
| --- | --- |
| 400 | `invalid_json`, `invalid_uuid`, `invalid_headers`, `invalid_idempotency_key` |
| 403 | `origin_denied` |
| 404 | `not_found` |
| 409 | `workflow_exists`, `idempotency_conflict`, `version_limit` |
| 413 | `body_too_large` |
| 415 | `json_required`, `unsupported_encoding` |
| 422 | `invalid_parameter`, `invalid_definition`, `invalid_run_request`, `workflow_name_mismatch`, `duplicate_json_key`, `invalid_json_number`, `invalid_json_string`, `json_limit`, `duplicate_task`, `too_many_edges`, `duplicate_dependency`, `self_dependency`, `unknown_dependency`, `invalid_collection`, `cycle` |
| 503 | `storage_unavailable` for database I/O, connection, transaction or deadline errors. |

### Run outcomes and retry behavior

Each task reaches one terminal outcome in topological order. A task whose direct dependencies all succeeded runs once for that computation. Its outcome is `succeeded` with JSON output and a null error code, or `failed` with a null output and a fixed handler error code. A task with any failed or skipped prerequisite becomes `skipped` with null output and `dependency_failed`. Independent branches proceed. The run is `failed` if any task failed. A committed failure is a normal HTTP 201 response, and replay returns HTTP 200 with that same failure.

Choose an idempotency key from `[A-Za-z0-9_.-]{1,64}`. Keys are case-sensitive, global to the local database and retained with the run. The normalized request is the version UUID. Repeating the same key and UUID returns the existing run including its original timestamps and results. Reusing the key with another UUID yields 409 once a run owns it. Failed validation and rolled-back inserts do not consume keys. A distinct key requests an independent run even for identical content.

If a connection drops or the client times out, the commit may already have succeeded. Resubmit with the same key and version UUID to resolve the ambiguity. Racing callers can both compute the pure DAG. PostgreSQL commits one run and its task rows for that key. Before commit, the database exposes no initiating or running state. After an interruption with no commit, the caller can submit again. The service has no automatic restart recovery or guarantee of exactly-once computation.

## Synthetic CLI examples

Start the stack as described in the [README](../README.md). Run this command from the repository root.

```bash
python3 scripts/reference_examples.py --web http://127.0.0.1:3001
```

The script creates two versions of one uniquely named workflow, submits both with distinct keys, verifies a replay for each, and reads both runs through the API and dashboard proxy. Both graphs execute in order `source, left, right, join`. Version 1 succeeds with `{"left":3,"right":7}` from `join`. In version 2, `left` fails, `right` still returns `7`, and `join` is skipped. Select the displayed workflow name and versions or run IDs in the dashboard. [Successful definition](../examples/diamond.json) · [Failure definition](../examples/failure.json)

To make the two API requests directly, create the first version from the example file and substitute the returned version `id` for `VERSION_ID`.

```bash
api=http://127.0.0.1:8766
curl --fail-with-body -H 'Content-Type: application/json' \
  --data-binary @examples/diamond.json "$api/v1/workflows"
curl --fail-with-body -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: diamond-cli-1' \
  --data '{"version_id":"VERSION_ID"}' "$api/v1/runs"
```
