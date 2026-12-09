type CheckStatus = "up" | "down";

export interface Readiness {
  status: "ready" | "unavailable";
  dependencies: { postgres: CheckStatus; redis: CheckStatus };
}

function isCheckStatus(value: unknown): value is CheckStatus {
  return value === "up" || value === "down";
}

function isReadiness(value: unknown): value is Readiness {
  if (typeof value !== "object" || value === null || !("dependencies" in value)) {
    return false;
  }
  const { dependencies } = value;
  if (
    typeof dependencies !== "object" || dependencies === null ||
    !("postgres" in dependencies) || !("redis" in dependencies) ||
    !isCheckStatus(dependencies.postgres) || !isCheckStatus(dependencies.redis) ||
    !("status" in value)
  ) {
    return false;
  }
  const healthy = dependencies.postgres === "up" && dependencies.redis === "up";
  return value.status === (healthy ? "ready" : "unavailable");
}

export async function fetchReadiness(signal: AbortSignal): Promise<Readiness> {
  const response = await fetch("/api/readyz", {
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
    cache: "no-store",
  });
  if (response.status !== 200 && response.status !== 503) {
    throw new Error("Readiness endpoint unavailable");
  }
  const payload: unknown = await response.json();
  if (!isReadiness(payload) || (response.status === 200) !== (payload.status === "ready")) {
    throw new Error("Invalid readiness response");
  }
  return payload;
}
