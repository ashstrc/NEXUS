"""Process-level barrier around the real worker's pure handler, only in tests."""

import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import UUID

from nexus.config import load_settings
from nexus.distributed_store import Claim, DistributedStore
from nexus.runtime import Outcome, execute_claim, run_worker, stop_on_signals
from nexus.wakeups import Wakeups
from nexus.workflow_store import WorkflowStore


async def serve(worker: UUID, barrier: Path) -> None:
    stopping = stop_on_signals()
    settings = load_settings()
    wakeups = Wakeups(settings)

    async def execute(claim: Claim) -> Outcome:
        if claim.task_id in {"left", "right"}:
            event = barrier / f"{worker}.json"
            event.with_suffix(".tmp").write_text(
                json.dumps({"pid": os.getpid(), "task": claim.task_id})
            )
            event.with_suffix(".tmp").replace(event)
            async with asyncio.timeout(15):
                while not (barrier / "release").exists():  # noqa: ASYNC110 - cross-process barrier
                    await asyncio.sleep(0.02)
        return await execute_claim(claim)

    try:
        await run_worker(
            DistributedStore(WorkflowStore(settings)),
            wakeups,
            stopping,
            worker,
            execute,
        )
    finally:
        await wakeups.close()


if __name__ == "__main__":
    asyncio.run(serve(UUID(sys.argv[1]), Path(sys.argv[2])))
