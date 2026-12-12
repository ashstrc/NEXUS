"""Independent scheduler and worker entrypoints for the local Compose stack."""

import argparse
import asyncio
import signal
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from nexus.config import load_settings
from nexus.distributed_store import Claim, DistributedStore
from nexus.wakeups import Wakeups, pause
from nexus.workflow import ContractError, Definition, run_handler
from nexus.workflow_store import WorkflowStore

type Outcome = tuple[str | None, str | None]
type Executor = Callable[[Claim], Awaitable[Outcome]]


async def execute_claim(claim: Claim) -> Outcome:
    """Evaluate only the pinned M1 handler with completed direct prerequisites."""
    definition = Definition.model_validate_json(claim.definition)
    task = next(task for task in definition.tasks if task.id == claim.task_id)
    try:
        return run_handler(task.handler, claim.outputs), None
    except ContractError as error:
        return None, error.code


async def run_scheduler(
    store: DistributedStore, wakeups: Wakeups, stopping: asyncio.Event
) -> None:
    while not stopping.is_set():
        try:
            hint = await store.reconcile()
            if hint is not None:
                await wakeups.publish(hint)
        except ContractError:
            await pause(stopping, 0.5)
            continue
        # A minimum delay dampens bursts of duplicate hints.
        await pause(stopping, 0.1)
        await wakeups.wait(stopping)


async def run_worker(
    store: DistributedStore,
    wakeups: Wakeups,
    stopping: asyncio.Event,
    worker_id: UUID,
    execute: Executor = execute_claim,
) -> None:
    while not stopping.is_set():
        try:
            claim = await store.claim(worker_id)
            if claim is None:
                await pause(stopping, 0.05)
                await wakeups.wait(stopping)
                continue
            # Claim transaction has committed. Once a claim is acquired, drain the
            # bounded handler and attempt its fenced write before graceful exit.
            output, error = await execute(claim)
            if await store.complete(claim, output=output, error=error):
                await wakeups.publish(claim.run_id)
        except ContractError:
            # Ambiguous or failed DB writes are resolved by durable state and expiry.
            # Avoid emitting driver messages, task payloads or claim metadata.
            await pause(stopping, 0.5)


def stop_on_signals() -> asyncio.Event:
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stopping.set)
    return stopping


async def serve(role: str) -> None:
    stopping = stop_on_signals()
    settings = load_settings()
    store = DistributedStore(WorkflowStore(settings))
    wakeups = Wakeups(settings)
    try:
        if role == "scheduler":
            print("NEXUS scheduler started.", flush=True)
            await run_scheduler(store, wakeups, stopping)
        else:
            worker_id = uuid4()
            print(f"NEXUS worker {worker_id} started.", flush=True)
            await run_worker(store, wakeups, stopping, worker_id)
    finally:
        await wakeups.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=["scheduler", "worker"])
    asyncio.run(serve(parser.parse_args().role))
