# Local workflow workspace

Start the Compose stack from the repository root and open the production web origin.

```sh
python3 scripts/init_env.py  # first run only
docker compose build
docker compose up --detach --wait --wait-timeout 90
```

Open [the workspace](http://127.0.0.1:3001/). The API remains at port 8766. To upgrade from M3, keep the Compose project, environment file and volumes, build the new images and start the stack. M4 uses the existing `0004_attempts` schema.

![Chromium capture of the desktop workflow builder with an unpublished diamond draft and the Collect configuration open](workspace-preview.png)

## Build and run a synthetic diamond

1. In **Builder**, select **Use diamond template**. Give the draft a unique workflow name. Select nodes in the canvas or use the task list. Try disconnecting **source** from **right**, then reconnect it by dragging from the source output handle to the right input handle or by selecting **Prerequisite** and pressing **Connect**.
2. Select **Validate**, then **Publish v1**. The library displays its version number. The inspector displays the immutable version ID and definition hash.
3. Open **Run published version**, keep the default policy, and submit. In **Distributed runs**, the join shows `{"left":3,"right":7}`. The task list shows stored output, timing and worker identities. **Attempts** expands the durable history.
4. Return to the published version and select **Edit as draft**. Change **left** to **Synthetic failure**, validate, and publish v2. Select v1 in **Version history** to inspect the unchanged first definition.
5. Run v2 with the default policy to observe permanent failure, a successful independent right branch, and a skipped join. To observe retry scheduling, launch v2 again with **Retry synthetic failures** and five attempts. The left task records its next eligible time. Cancel while the run is active to verify that the pending join is cancelled and completed results remain visible. A run that already finished stays terminal.

The toolbar buttons add tasks without drag and drop. The right panel can select, rename, remove and connect nodes, change handler inputs and select explicit Collect outputs. The canvas has built-in zoom and fit controls. On a narrow screen, the library, editor and configuration stack in reading order. **System & reference** preserves readiness and synchronous run inspection.

## Verification

```sh
uv sync --locked
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked mypy
uv run --locked pytest -m 'not postgres'
bash scripts/test_postgres.sh
(cd web && npm ci && npm run lint && npm run typecheck && npm test && npm run build)
(cd web && npm exec -- playwright install --only-shell chromium)
NEXUS_SMOKE_BROWSER=1 bash scripts/smoke.sh
uv audit --no-dev
(cd web && npm audit --omit=dev)
```

The last smoke command creates a disposable Compose project. It tests the production nginx boundary with raw HTTP rejection cases and a real Chromium cross-origin request. Chromium edits and executes a workflow, monitors retry eligibility, cancels with actual API state, reloads prior history and exercises keyboard controls at 390 px. It stops and restarts only the disposable scheduler to keep the retry state observable. It uses no production fault-injection route.

React Flow is bundled from the pinned MIT-licensed `@xyflow/react` package. Playwright is an Apache-2.0 test dependency. The production build emits `/third-party-notices.txt` with the upstream runtime notices. The NEXUS license decision remains pending. [Browser trust boundary, recovery after uncertain responses and known limits](adr/0004-browser-workspace.md)
