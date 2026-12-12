# ADR 0004 · Visual workflow workspace and local browser writes

**Status** Accepted for M4.

## Drafts and immutable records

React Flow renders an in-memory draft and its dependency edges. Each draft task has a stable internal key. Dependency and Collect references point to that key, so a rename changes serialized task IDs without redirecting references. Deleting a task removes incidental edges. If a Collect handler explicitly requests that output, the operator must deselect it first. Position is presentation state. Initial positions derive deterministically from dependency depth and topological order. The same layout is recreated when opening a published version.

The browser applies the v1 identifier, task, edge, JSON, depth, number and input limits before requesting validation. Duplicate keys are detected from the original JSON text, including escaped spellings. The validate-only endpoint runs the authoritative M1 parser and ordering logic and returns a hash and task order. It opens no database transaction. The exact serialized draft must pass validation before Publish becomes available. Publication validates again and commits through the existing workflow/version APIs. No schema migration is required. Published snapshots remain immutable, and the original IDs and hashes continue to identify them.

Draft edits stay in memory and prompt before discard or replacement. Browser reload destroys the draft after confirmation. Graph positions are session-local. A publication has one in-flight request. On a lost response or uncertain server error, use Refresh version history and inspect any committed version before another explicit validation and publish. M4 uses the existing non-idempotent publication contract, so concurrent publication from independent tabs can still create distinct versions. Execution uses an explicit published version and a separate in-memory idempotency key for each submission intent. An uncertain submission can replay the same key, policy and version. Reloading loses the browser's pending intent, so inspect run history before submitting again.

## Browser write boundary

The production web origin is plain HTTP on the configured IPv4 loopback port, with `localhost` and `127.0.0.1` as the accepted Host names. Nginx rejects other hosts and verifies the raw loopback Host authority. Origin must exactly equal the incoming scheme and raw Host, including the port when present. Cross-port, null and missing origins are denied for browser writes. `Sec-Fetch-Site` can be absent or `same-origin`. Mutation requests require JSON and obey the 64 KiB nginx limit, followed by application-level content, encoding and size checks.

The only browser mutations use `POST /api/control/v1/` and one canonical raw target below. Query strings, alternate encodings and normalized spellings do not match the write allowlist.

| Browser path suffix | Existing or additive API operation |
| --- | --- |
| `workflows` | Create a workflow and v1 |
| `workflows/{workflow_id}/versions` | Create an immutable version |
| `workflow-validation` | Validate a definition without persistence |
| `distributed-runs` | Submit a published version for distributed execution |
| `distributed-runs/{run_id}/cancel` | Cancel a distributed run |

The upstream is fixed. Nginx suppresses arbitrary request headers on these writes and passes the verified Host and Origin pair, JSON content metadata, Fetch Metadata and idempotency key. The API repeats its Host, Origin and request validation against these forwarded values. It obtains the scheme from the server connection with proxy headers disabled. It does not use `Forwarded` or `X-Forwarded-*` for trust. Direct CLI requests keep their previous local API behavior, including omitted Origin. The existing `/api/v1` proxy and Vite development proxy remain read-only. Neither surface provides CORS, authentication, or protection against a trusted local program forging HTTP headers.

Scripts and style sheets are served locally. CSP retains `script-src 'self'`, `style-src 'self'`, `default-src 'none'` and `frame-ancestors 'none'`. The added `style-src-attr 'unsafe-inline'` permits only inline style attributes, which React Flow uses for geometry and viewport transforms. This also permits other inline CSS attributes anywhere on this origin. The UI renders user strings as text, and external fetches and script execution remain restricted. Access logs stay off. Sensitive API responses carry `Cache-Control: no-store`. No browser credentials or private worker fences are exposed.

## Live inspection

The distributed monitor lays out the dependency graph from tasks copied from the pinned version at admission. Each detail read uses the existing consistent database snapshot. Polling runs every two seconds for active views and stops for terminal detail. Selection changes and unmount abort in-flight reads. A failed fetch shows an unavailable record with retry. Cancellation requires confirmation and refreshes the authoritative state, including when the run concludes first. The status and synchronous reference inspector remain available in a separate view.
