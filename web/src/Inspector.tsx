import { useEffect, useState, type ReactNode } from "react";
import {
  runDetail, runsPage, versionDetail, versionsPage, workflowsPage,
  type Page, type Run, type Version, type Workflow,
} from "./workflowResponses";

function Remote<T>({ path, decode, children }: {
  path: string;
  decode: (data: unknown) => T;
  children: (data: T) => ReactNode;
}) {
  const [state, setState] = useState<{ path: string; data: T } | { path: string; error: true }>();
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await fetch(path, {
          cache: "no-store",
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]),
        });
        if (!response.ok) throw new Error("Request failed");
        const data = decode(await response.json());
        if (!controller.signal.aborted) setState({ path, data });
      } catch {
        if (!controller.signal.aborted) setState({ path, error: true });
      }
    }
    void load();
    return () => controller.abort();
  }, [path, decode, attempt]);

  if (state?.path !== path) return <p role="status">Loading records…</p>;
  if ("error" in state) return (
    <div className="load-error">
      <p role="alert">Records could not be loaded.</p>
      <button onClick={() => { setState(undefined); setAttempt(attempt + 1); }}>Retry</button>
    </div>
  );
  return children(state.data);
}

function History<T>({ path, decode, empty, children }: {
  path: string;
  decode: (data: unknown) => Page<T>;
  empty: string;
  children: (item: T) => ReactNode;
}) {
  const [cursors, setCursors] = useState<(string | number | null)[]>([null]);
  const cursor = cursors[cursors.length - 1];
  const url = `${path}?limit=10${cursor === null ? "" : `&cursor=${encodeURIComponent(cursor)}`}`;
  return (
    <Remote path={url} decode={decode}>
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

function Prerequisites({ dependencies }: { dependencies: string[] }) {
  return <span className="prerequisites">{dependencies.length ? `Depends on ${dependencies.join(", ")}` : "No prerequisites"}</span>;
}

export function Inspector() {
  const [workflow, setWorkflow] = useState<Workflow>();
  const [version, setVersion] = useState<Version>();
  const [run, setRun] = useState<Run>();
  const root = "/api/v1";

  return (
    <section className="inspector" aria-labelledby="inspector">
      <h2 id="inspector">Workflow and run history</h2>
      <div className="history-grid">
        <section className="history" aria-labelledby="workflows">
          <h3 id="workflows">Workflows</h3>
          <History path={`${root}/workflows`} decode={workflowsPage} empty="No workflows recorded.">
            {(entry) => (
              <li key={entry.id}>
                <button aria-pressed={workflow?.id === entry.id} onClick={() => {
                  setWorkflow(entry);
                  setVersion(undefined);
                }}>{entry.name}</button>
              </li>
            )}
          </History>
          {workflow && (
            <div className="record-detail">
              <h4>{workflow.name} versions</h4>
              <History key={workflow.id} path={`${root}/workflows/${workflow.id}/versions`} decode={versionsPage} empty="No versions recorded.">
                {(entry) => (
                  <li key={entry.id}>
                    <button aria-pressed={version?.id === entry.id} onClick={() => setVersion(entry)}>Version {entry.version}</button>
                  </li>
                )}
              </History>
              {version && (
                <Remote path={`${root}/workflows/${workflow.id}/versions/${version.version}`} decode={versionDetail}>
                  {({ tasks, definition }) => (
                    <>
                      <ol className="task-order" aria-label="Deterministic task order">
                        {tasks.map((task) => (
                          <li key={task.id}>
                            <strong>{task.id}</strong> <span className="handler">{task.handler}</span>
                            <Prerequisites dependencies={task.depends_on} />
                          </li>
                        ))}
                      </ol>
                      <details>
                        <summary>Definition JSON</summary>
                        <pre>{JSON.stringify(definition, null, 2)}</pre>
                      </details>
                    </>
                  )}
                </Remote>
              )}
            </div>
          )}
        </section>
        <section className="history" aria-labelledby="runs">
          <h3 id="runs">Reference runs</h3>
          <History path={`${root}/runs`} decode={runsPage} empty="No runs recorded.">
            {(entry) => (
              <li key={entry.id}>
                <button aria-pressed={run?.id === entry.id} onClick={() => setRun(entry)}>
                  <time dateTime={entry.started_at}>{new Date(entry.started_at).toLocaleString()}</time>
                  <span className={entry.status}>{entry.status}</span>
                  <small>{entry.id}</small>
                </button>
              </li>
            )}
          </History>
          {run && (
            <div className="record-detail">
              <h4>Run tasks</h4>
              <Remote path={`${root}/runs/${run.id}`} decode={runDetail}>
                {(detail) => (
                  <>
                    <p>Version <code>{detail.version_id}</code></p>
                    <ol className="task-order" aria-label="Run task results">
                      {detail.tasks.map((task) => (
                        <li key={task.task_id}>
                          <strong>{task.task_id}</strong> <span className={task.status}>{task.status}</span>
                          <Prerequisites dependencies={task.depends_on} />
                          {task.error_code && <code>{task.error_code}</code>}
                          {task.status === "succeeded" && (
                            <details>
                              <summary>Output</summary>
                              <pre>{JSON.stringify(task.output, null, 2)}</pre>
                            </details>
                          )}
                        </li>
                      ))}
                    </ol>
                  </>
                )}
              </Remote>
            </div>
          )}
        </section>
      </div>
    </section>
  );
}
