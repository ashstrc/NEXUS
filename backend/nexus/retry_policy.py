"""Strict per-run policy, applied to every task in the immutable graph."""

from typing import Annotated

from pydantic import Field

from nexus.workflow import StrictModel
from nexus.workflow_api import RunRequest

LEASE_SECONDS = 10
HEARTBEAT_SECONDS = 2
MAX_ATTEMPTS = 5


class RetryPolicy(StrictModel):
    max_attempts: Annotated[int, Field(ge=1, le=MAX_ATTEMPTS)] = 3
    attempt_timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 60
    retry_synthetic_failure: bool = False


class DistributedRequest(RunRequest):
    policy: RetryPolicy = Field(default_factory=RetryPolicy)
