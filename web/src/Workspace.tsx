import { useEffect, useMemo, useRef, useState } from "react";
import { RequestError, message, read, write } from "./control";
import { Dashboard } from "./Dashboard";
import { DistributedInspector } from "./DistributedInspector";
import { GraphCanvas, paletteMime } from "./GraphCanvas";
import {
  addTask, connect, diamond, disconnect, fromDefinition, removeTask, rename, serialize, updateTask,
  type Definition, type Draft, type Kind, type Point,
} from "./graphDraft";
import { Inspector } from "./Inspector";
import { History } from "./Remote";
import { fetchReadiness, type Readiness } from "./readiness";
import { isKind, kindLabels, TaskPanel } from "./TaskPanel";
import {
  distributedSummary, publication, validatedHash, versionsPage, workflowsPage,
  type Publication, type Workflow,
} from "./workflowResponses";

type View = "builder" | "runs" | "reference";
type Policy = { max_attempts: number; attempt_timeout_seconds: number; retry_synthetic_failure: boolean };
interface Intent { key: string; version_id: string; policy: Policy }

function HealthBadge() {
  const [status, setStatus] = useState<Readiness | null>();
  useEffect(() => {
    const controller = new AbortController();
    let next: number | undefined;
    async function check() {
      try {
        const current = await fetchReadiness(controller.signal);
        if (!controller.signal.aborted) setStatus(current);
      } catch {
        if (!controller.signal.aborted) setStatus(null);
      }
      if (!controller.signal.aborted) next = window.setTimeout(check, 10000);
    }
    void check();
    return () => { controller.abort(); window.clearTimeout(next); };
  }, []);
  return <span className={`health-badge ${status?.status === "ready" ? "healthy" : ""}`} role="status">
    <span aria-hidden="true" />
    {status === undefined ? "Checking services" : status === null ? "API unreachable" :
      status.status === "ready" ? "System ready" :
        `${[status.dependencies.postgres === "down" && "PostgreSQL", status.dependencies.redis === "down" && "Redis"].filter(Boolean).join(" and ")} unavailable`}
  </span>;
}

function validateDraft(draft: Draft | null): { definition: Definition; encoded: string } | string {
  if (!draft) return "";
  try {
    const definition = serialize(draft);
    return { definition, encoded: JSON.stringify(definition) };
  } catch (error) {
    return error instanceof Error ? error.message : "Check task configuration.";
  }
}

export function Workspace() {
  const [view, setView] = useState<View>("builder");
  const [selectedWorkflow, setSelectedWorkflow] = useState<Workflow>();
  const [published, setPublished] = useState<Publication>();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [dirty, setDirty] = useState(false);
  const [selection, setSelection] = useState<string>();
  const [session, setSession] = useState(0);
  const [catalog, setCatalog] = useState(0);
  const [checked, setChecked] = useState("");
  const [ambiguous, setAmbiguous] = useState(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ error?: boolean; text: string }>();
  const [runId, setRunId] = useState<string>();
  const [intent, setIntent] = useState<Intent>();
  const mutex = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);

  const validation = useMemo(() => validateDraft(draft), [draft]);
  const snapshot = useMemo(() => published ? fromDefinition(published.definition) : null, [published]);
  const displayed = draft ?? snapshot;
  const focused = displayed?.tasks.find((task) => task.key === selection);

  useEffect(() => {
    if (!dirty) return;
    function prompt(event: BeforeUnloadEvent) { event.preventDefault(); event.returnValue = ""; }
    window.addEventListener("beforeunload", prompt);
    return () => window.removeEventListener("beforeunload", prompt);
  }, [dirty]);

  function go(target: View) {
    setView(target);
    window.requestAnimationFrame(() => heading.current?.focus());
  }

  async function perform(action: () => Promise<void>, onError?: (error: unknown) => void) {
    if (mutex.current) return;
    mutex.current = true;
    setBusy(true);
    setFeedback(undefined);
    try {
      await action();
    } catch (error) {
      if (onError) onError(error);
      else setFeedback({ error: true, text: message(error) });
    } finally {
      mutex.current = false;
      setBusy(false);
    }
  }

  function okayToReplace() {
    if (ambiguous) {
      setFeedback({ error: true, text: "Refresh publication history before replacing this draft." });
      return false;
    }
    return !dirty || window.confirm("Discard the unpublished draft changes?");
  }

  function start(value: Draft | null) {
    setDraft(value);
    setSelection(value?.tasks[0]?.key);
    setSession(session + 1);
    setDirty(Boolean(value?.tasks.length));
    setChecked("");
    setFeedback(undefined);
  }

  function begin(template: boolean) {
    if (!okayToReplace()) return;
    setPublished(undefined);
    setSelectedWorkflow(undefined);
    start(template ? diamond() : { name: "", tasks: [] });
    go("builder");
  }

  function edit(change: (before: Draft) => Draft) {
    if (!draft || busy || ambiguous) return;
    try {
      setDraft(change(draft));
      setDirty(true);
      setFeedback(undefined);
    } catch (error) {
      setFeedback({ error: true, text: error instanceof Error ? error.message : "The edit was rejected." });
    }
  }

  function createTask(kind: Kind, point?: Point) {
    if (!draft || busy || ambiguous) return;
    const key = crypto.randomUUID();
    setSelection(key);
    edit((previous) => addTask(previous, kind, key, point));
  }

  function selectVersion(workflow: Workflow, version: number) {
    if (!okayToReplace()) return;
    void perform(async () => {
      const next = await read(`/workflows/${workflow.id}/versions/${version}`, publication);
      setSelectedWorkflow(workflow);
      setPublished(next);
      start(null);
      go("builder");
    });
  }

  function validate() {
    if (typeof validation === "string" || ambiguous) return;
    void perform(async () => {
      await write("/workflow-validation", validation.definition, validatedHash);
      setChecked(validation.encoded);
      setFeedback({ text: "The server validated this draft." });
    });
  }

  function publish() {
    if (typeof validation === "string" || checked !== validation.encoded || ambiguous) return;
    void perform(async () => {
      const path = published ? `/workflows/${published.workflow_id}/versions` : "/workflows";
      const { data } = await write(path, validation.definition, publication);
      setPublished(data);
      setSelectedWorkflow({ id: data.workflow_id, name: data.definition.name });
      setCatalog(catalog + 1);
      start(null);
      setFeedback({ text: `Published version ${data.version}.` });
    }, (error) => {
      if (!(error instanceof RequestError) || error.status >= 500) {
        setAmbiguous(true);
        setFeedback({ error: true, text: "Publication outcome unknown. Refresh version history before trying again." });
      } else setFeedback({ error: true, text: message(error) });
      setChecked("");
    });
  }

  function refreshPublication() {
    if (!draft) return;
    void perform(async () => {
      const page = await read(`/workflows?name=${encodeURIComponent(draft.name)}`, workflowsPage);
      const found = page.items[0];
      if (found) await read(`/workflows/${found.id}/versions?limit=10`, versionsPage);
      setSelectedWorkflow(found);
      setCatalog(catalog + 1);
      setAmbiguous(false);
      setFeedback({ text: found
        ? "Version history refreshed. Open the version to check whether publication succeeded before publishing again."
        : "The workflow name is absent from the library. Validate the draft before another publication." });
    });
  }

  function submitRun(policy: Policy) {
    if (!published || draft || intent) return;
    void run({ key: crypto.randomUUID(), version_id: published.id, policy });
  }

  async function run(request: Intent) {
    await perform(async () => {
      setIntent(request);
      const { data, status } = await write("/distributed-runs", {
        version_id: request.version_id, policy: request.policy,
      }, distributedSummary, request.key);
      setRunId(data.id);
      setIntent(undefined);
      setFeedback({ text: status === 200 ? "Recovered the existing submission." : "Distributed run submitted." });
      go("runs");
    }, (error) => {
      if (!(error instanceof RequestError) || error.status >= 500) {
        setFeedback({ error: true, text: "Submission outcome unknown. Retry the same intent to find the existing run." });
      } else if (error.status === 429) {
        setFeedback({ error: true, text: message(error) });
      } else {
        setIntent(undefined);
        setFeedback({ error: true, text: message(error) });
      }
    });
  }

  const editable = Boolean(draft && !busy && !ambiguous);
  const navigate = (target: View, title: string) => <button type="button" className="work-nav" aria-current={view === target ? "page" : undefined} onClick={() => go(target)}>{title}</button>;

  return (
    <div className="workspace">
      <a href="#workspace-title" className="skip-link">Skip to workspace</a>
      <header className="workspace-header">
        <div className="workspace-brand"><span className="brand-mark" aria-hidden="true"><i /><i /><i /></span><strong>NEXUS</strong></div>
        <nav aria-label="Workspace">{navigate("builder", "Builder")}{navigate("runs", "Distributed runs")}{navigate("reference", "System & reference")}</nav>
        <HealthBadge />
      </header>
      <main className="workspace-main">
        <div className="workspace-title">
          <div><h1 id="workspace-title" tabIndex={-1} ref={heading}>
            {view === "builder" ? "Workflow builder" : view === "runs" ? "Distributed execution" : "System & reference"}
          </h1></div>
          {view === "builder" && <button className="primary" disabled={busy || ambiguous} onClick={() => begin(false)}>New workflow</button>}
        </div>
        {feedback && <p className={`action-note ${feedback.error ? "note-error" : ""}`} role={feedback.error ? "alert" : "status"}>{feedback.text}</p>}
        {intent && <div className="action-note intent">
          <span>Pending submission for version <code>{intent.version_id}</code></span>
          <button disabled={busy} onClick={() => { void run(intent); }}>Retry same submission</button>
          <button disabled={busy} onClick={() => {
            if (window.confirm("Discard the submission intent? An accepted run may still be in history.")) setIntent(undefined);
          }}>Discard intent</button>
        </div>}
        {view === "builder" && (
          <div className="builder-layout">
            <aside className="work-panel library" aria-labelledby="library-heading">
              <h2 id="library-heading">Workflow library</h2>
              <History key={`workflows-${catalog}`} path="/api/v1/workflows" decode={workflowsPage} empty="No published workflows.">
                {(workflow) => <li key={workflow.id}><button aria-pressed={selectedWorkflow?.id === workflow.id}
                  onClick={() => setSelectedWorkflow(workflow)}>{workflow.name}</button></li>}
              </History>
              {selectedWorkflow && (
                <section className="library-versions" aria-label="Version history">
                  <h3>{selectedWorkflow.name} versions</h3>
                  <History key={`${selectedWorkflow.id}-${catalog}`} path={`/api/v1/workflows/${selectedWorkflow.id}/versions`} decode={versionsPage} empty="No versions.">
                    {(version) => <li key={version.id}><button disabled={busy || ambiguous} aria-pressed={published?.id === version.id}
                      onClick={() => selectVersion(selectedWorkflow, version.version)}>Version {version.version}</button></li>}
                  </History>
                </section>
              )}
            </aside>
            <section className="work-panel builder-canvas" aria-label="Workflow editor">
              {displayed ? (
                <>
                  <div className="canvas-toolbar">
                    {draft ? <label className="workflow-name">Workflow name<input value={draft.name} readOnly={Boolean(published) || !editable}
                      maxLength={64} onChange={(event) => edit((before) => ({ ...before, name: event.target.value }))} /></label> :
                      <h2>{published?.definition.name}</h2>}
                    <span className={`state-pill ${draft ? "draft-state" : "succeeded"}`}>
                      {draft ? dirty ? "Unsaved draft" : "Draft" : `Published · v${published?.version}`}
                    </span>
                  </div>
                  {editable && <div className="task-palette" aria-label="Task palette">{Object.entries(kindLabels).map(([kind, label]) =>
                    isKind(kind) && <button key={kind} draggable onDragStart={(event) => event.dataTransfer.setData(paletteMime, kind)}
                      onClick={() => createTask(kind)}>{kind === "add" ? label : `Add ${label}` }</button>
                  )}</div>}
                  <GraphCanvas key={session} tasks={displayed.tasks.map((task) => ({ ...task, label: kindLabels[task.kind] }))}
                    selected={selection} onSelect={setSelection}
                    onConnect={editable ? (parent, child) => edit((before) => connect(before, parent, child)) : undefined}
                    onMove={editable ? (key, point) => setDraft((before) => before && updateTask(before, key, { point })) : undefined}
                    onDropTask={editable ? (kind, point) => { if (isKind(kind)) createTask(kind, point); } : undefined} />
                  <div className="canvas-footer">
                    <span>{displayed.tasks.length} tasks · {displayed.tasks.reduce((sum, task) => sum + task.parents.length, 0)} dependencies</span>
                    {draft ? (
                      <div className="actions">
                        {ambiguous ? <button onClick={refreshPublication} disabled={busy}>Refresh version history</button> : (
                          <>
                            <button onClick={() => { if (okayToReplace()) start(null); }} disabled={busy}>Discard draft</button>
                            <button onClick={validate} disabled={busy || typeof validation === "string"}>Validate</button>
                            <button className="primary" onClick={publish} disabled={busy || typeof validation === "string" || checked !== validation.encoded}>
                              {published ? "Publish new version" : "Publish v1"}
                            </button>
                          </>
                        )}
                      </div>
                    ) : snapshot && <button className="primary" disabled={busy} onClick={() => start(snapshot)}>Edit as draft</button>}
                  </div>
                  {draft && <p className="validation-state" role="status">
                    {typeof validation === "string" ? validation : checked === validation.encoded ? "Server validated" : "Ready for validation"}
                  </p>}
                  {published && <dl className="publication-meta">
                    <div><dt>{draft ? "Source version" : "Version ID"}</dt><dd><code>{published.id}</code></dd></div>
                    <div><dt>Definition hash</dt><dd><code>{published.definition_hash}</code></dd></div>
                    {!draft && <div><dt>Validation</dt><dd>Server validated</dd></div>}
                  </dl>}
                  {!draft && published && <RunControls key={published.id} disabled={busy || Boolean(intent)} onRun={submitRun} />}
                </>
              ) : (
                <div className="welcome">
                  <div className="welcome-graph" aria-hidden="true"><span /><span /><span /><span /></div>
                  <h2>Build a workflow</h2>
                  <p>Start with a diamond draft, create a blank workflow, or open a published version from the library.</p>
                  <button className="primary" onClick={() => begin(true)}>Use diamond template</button>
                </div>
              )}
            </section>
            <aside className="work-panel configuration" aria-labelledby="task-heading">
              <h2 id="task-heading">Task configuration</h2>
              {displayed?.tasks.length ? <ul className="task-nav" aria-label="Task list">{displayed.tasks.map((task) => (
                <li key={task.key}><button aria-pressed={selection === task.key} aria-label={`Select task ${task.id}`}
                  onClick={() => setSelection(task.key)}>{task.id}</button></li>
              ))}</ul> : null}
              {focused && displayed ? <TaskPanel key={`${focused.key}:${focused.id}`} task={focused} tasks={displayed.tasks}
                editable={editable} onRename={(id) => edit((before) => rename(before, focused.key, id))}
                onUpdate={(edits) => edit((before) => updateTask(before, focused.key, edits))}
                onConnect={(parent) => edit((before) => connect(before, parent, focused.key))}
                onDisconnect={(parent) => edit((before) => disconnect(before, parent, focused.key))}
                onRemove={() => edit((before) => removeTask(before, focused.key))} /> : <p>Select a task to inspect its settings.</p>}
            </aside>
          </div>
        )}
        {view === "runs" && <DistributedInspector initialRunId={runId} interactive />}
        {view === "reference" && <Dashboard embedded><Inspector /></Dashboard>}
      </main>
    </div>
  );
}

function RunControls({ disabled, onRun }: { disabled: boolean; onRun: (policy: Policy) => void }) {
  const [attempts, setAttempts] = useState("3");
  const [deadline, setDeadline] = useState("60");
  const [retry, setRetry] = useState(false);
  const valid = /^[1-5]$/.test(attempts) && /^[1-9][0-9]{0,2}$/.test(deadline) && Number(deadline) <= 120;
  return (
    <details className="run-controls">
      <summary>Run published version</summary>
      <form onSubmit={(event) => {
        event.preventDefault();
        if (valid && !disabled) onRun({ max_attempts: Number(attempts), attempt_timeout_seconds: Number(deadline), retry_synthetic_failure: retry });
      }}>
        <label>Maximum attempts<input type="number" min={1} max={5} required value={attempts} onChange={(event) => setAttempts(event.target.value)} /></label>
        <label>Attempt timeout (seconds)<input type="number" min={1} max={120} required value={deadline} onChange={(event) => setDeadline(event.target.value)} /></label>
        <label className="check"><input type="checkbox" checked={retry} onChange={(event) => setRetry(event.target.checked)} />Retry synthetic failures</label>
        <button className="primary" disabled={!valid || disabled}>Submit distributed run</button>
      </form>
    </details>
  );
}
