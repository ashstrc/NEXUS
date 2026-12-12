import { useEffect, useState, type ReactNode } from "react";
import type { Page } from "./workflowResponses";

export function Remote<T>({ path, decode, shouldPoll, children }: {
  path: string;
  decode: (data: unknown) => T;
  shouldPoll?: (data: T) => boolean;
  children: (data: T) => ReactNode;
}) {
  const [state, setState] = useState<{ path: string; data: T } | { path: string; error: true }>();
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let nextCheck: number | undefined;
    async function load() {
      try {
        const response = await fetch(path, {
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]),
        });
        if (!response.ok) throw new Error("Request failed");
        const data = decode(await response.json());
        if (!controller.signal.aborted) {
          setState({ path, data });
          if (shouldPoll?.(data)) nextCheck = window.setTimeout(load, 2000);
        }
      } catch {
        if (!controller.signal.aborted) setState({ path, error: true });
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(nextCheck);
    };
  }, [path, decode, shouldPoll, attempt]);

  if (state?.path !== path) return <p role="status">Loading records…</p>;
  if ("error" in state) return (
    <div className="load-error">
      <p role="alert">Records could not be loaded.</p>
      <button onClick={() => { setState(undefined); setAttempt(attempt + 1); }}>Retry</button>
    </div>
  );
  return children(state.data);
}

export function History<T>({ path, decode, poll, empty, children }: {
  path: string;
  decode: (data: unknown) => Page<T>;
  empty: string;
  poll?: boolean;
  children: (item: T) => ReactNode;
}) {
  const [cursors, setCursors] = useState<(string | number | null)[]>([null]);
  const cursor = cursors[cursors.length - 1];
  const url = `${path}?limit=10${cursor === null ? "" : `&cursor=${encodeURIComponent(cursor)}`}`;
  return (
    <Remote path={url} decode={decode} shouldPoll={poll ? alwaysPoll : undefined}>
      {(page) => (
        <>
          {page.items.length ? <ul className="records">{page.items.map(children)}</ul> : <p>{empty}</p>}
          {(cursors.length > 1 || page.next_cursor !== null) && (
            <div className="pagination">
              <button disabled={cursors.length === 1} onClick={() => setCursors(cursors.slice(0, -1))}>Previous</button>
              <button disabled={page.next_cursor === null} onClick={() => setCursors([...cursors, page.next_cursor])}>Next</button>
            </div>
          )}
        </>
      )}
    </Remote>
  );
}

function alwaysPoll() { return true; }
