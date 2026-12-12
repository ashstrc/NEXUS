import { useState } from "react";
import { Prerequisites } from "./Inspector";
import { History, Remote } from "./Remote";
import { distributedDetail, distributedPage } from "./workflowResponses";

const path = "/api/v1/distributed-runs";

function live(run: { status: string }) {
  return run.status === "queued" || run.status === "running";
}

function LocalTime({ stamp }: { stamp: string }) {
  return <time dateTime={stamp}>{new Date(stamp).toLocaleString()}</time>;
}

function Times({ values }: { values: [string, string | null][] }) {
  return (
    <dl className="record-times">
      {values.map(([label, stamp]) => stamp && (
        <div key={label}><dt>{label}</dt><dd><LocalTime stamp={stamp} /></dd></div>
      ))}
    </dl>
  );
}

export function DistributedInspector() {
  const [selected, setSelected] = useState<string>();

  return (
    <section className="inspector" aria-labelledby="distributed">
      <h2 id="distributed">Distributed runs</h2>
      <div className="history-grid">
        <section className="history" aria-labelledby="distributed-history">
          <h3 id="distributed-history">History</h3>
          <History path={path} decode={distributedPage} poll empty="No distributed runs recorded.">
            {(run) => (
              <li key={run.id}>
                <button aria-pressed={selected === run.id} onClick={() => setSelected(run.id)}>
                  <LocalTime stamp={run.created_at} />
                  <span className={run.status}>{run.status}</span>
                  <small>{run.id}</small>
                </button>
              </li>
            )}
          </History>
        </section>

        <section className="history" aria-labelledby="distributed-tasks">
          <h3 id="distributed-tasks">Distributed run tasks</h3>
          {selected ? (
            <Remote path={`${path}/${selected}`} decode={distributedDetail} shouldPoll={live}>
              {(run) => (
                <>
                  <p role="status">Run <span className={run.status}>{run.status}</span></p>
                  <p>Version <code>{run.version_id}</code></p>
                  <Times values={[["Queued", run.created_at], ["Started", run.started_at], [run.cancelled_at ? "Cancelled" : "Finished", run.finished_at]]} />
                  <ol className="task-order" aria-label="Distributed task results">
                    {run.tasks.map((task) => (
                      <li key={task.task_id}>
                        <strong>{task.task_id}</strong> <span className={task.status}>{task.status === "retry_wait" ? "Waiting to retry" : task.status}</span>
                        <Prerequisites dependencies={task.depends_on} />
                        {task.worker_id && <p>Worker <code>{task.worker_id}</code></p>}
                        {task.error_code && <code>{task.error_code}</code>}
                        {task.next_eligible_at && (
                          <>
                            <p>Retry reason <code>{task.attempts.at(-1)?.error_code}</code></p>
                            <p>Next retry <LocalTime stamp={task.next_eligible_at} /></p>
                          </>
                        )}
                        {task.attempt_count > 0 && (
                          <details className="task-details">
                            <summary>Attempts ({task.attempt_count})</summary>
                            <ol className="attempt-history" aria-label={`${task.task_id} attempt history`}>
                              {task.attempts.map((attempt) => (
                                <li key={attempt.number}>
                                  <strong>Attempt {attempt.number}</strong>{" "}
                                  <span className={attempt.status}>{attempt.status.replaceAll("_", " ")}</span>
                                  <p>Worker <code>{attempt.worker_id}</code></p>
                                  {attempt.error_code && <code>{attempt.error_code}</code>}
                                  <Times values={[
                                    ["Started", attempt.started_at], ["Heartbeat", attempt.heartbeat_at],
                                    ["Lease expiry", attempt.lease_expires_at], ["Execution deadline", attempt.execution_deadline],
                                    ["Finished", attempt.finished_at], ["Retry eligible", attempt.retry_at],
                                  ]} />
                                </li>
                              ))}
                            </ol>
                          </details>
                        )}
                        {(task.ready_at || task.finished_at) && (
                          <details className="task-details">
                            <summary>Task timing</summary>
                            <Times values={[["Ready", task.ready_at], ["Started", task.started_at], ["Last lease expiry", task.claim_deadline], ["Finished", task.finished_at]]} />
                          </details>
                        )}
                        {task.status === "succeeded" && (
                          <details className="task-details">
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
          ) : <p>Select a distributed run to inspect its tasks.</p>}
        </section>
      </div>
    </section>
  );
}
