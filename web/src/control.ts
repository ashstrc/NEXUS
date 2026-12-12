export class RequestError extends Error {
  constructor(public status: number, public code: string) { super(code); }
}

const explanations: Record<string, string> = {
  workflow_exists: "A published workflow already uses that name. Select it from the library or choose another name.",
  workflow_name_mismatch: "Published workflow names are fixed when creating a new version.",
  queue_full: "The distributed queue is full. Retry this execution after an active run finishes.",
  idempotency_conflict: "That submission key belongs to another execution intent.",
  origin_denied: "Open the production workspace on its local origin to make changes.",
  json_required: "The server requires a JSON request.",
  invalid_definition: "The server rejected the workflow definition.",
  invalid_run_request: "Check the retry policy and published version.",
  body_too_large: "The definition exceeds the request size limit.",
  cycle: "The workflow contains a dependency cycle.",
  run_terminal: "The run finished before cancellation could commit.",
};

export function message(error: unknown): string {
  if (error instanceof RequestError) {
    if (error.status === 404 || error.status === 405) return "This action requires the production workspace or an existing record.";
    return explanations[error.code] ?? "The service declined this action. Check readiness and try again.";
  }
  return "The service could not be reached or the response could not be verified.";
}

export async function read<T>(path: string, decode: (value: unknown) => T): Promise<T> {
  const response = await fetch(`/api/v1${path}`, { cache: "no-store", signal: AbortSignal.timeout(8000) });
  if (!response.ok) throw new RequestError(response.status, "read_failed");
  return decode(await response.json());
}

export async function write<T>(
  path: string, body: unknown, decode: (value: unknown) => T, key?: string,
): Promise<{ data: T; status: number }> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (key) headers["Idempotency-Key"] = key;
  const response = await fetch(`/api/control/v1${path}`, {
    method: "POST", headers, body: JSON.stringify(body), cache: "no-store",
    credentials: "same-origin", redirect: "error", signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const code = payload && typeof payload === "object" && "error" in payload && typeof payload.error === "string"
      ? payload.error : "request_failed";
    throw new RequestError(response.status, code);
  }
  return { data: decode(await response.json()), status: response.status };
}
