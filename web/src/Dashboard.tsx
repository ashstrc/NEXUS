import { useEffect, useState, type ReactNode } from "react";
import { fetchReadiness, type Readiness } from "./readiness";

type Status =
  | { kind: "loading" }
  | { kind: "unreachable"; at: Date }
  | { kind: "reported"; at: Date; report: Readiness };

const dependencies = [
  { key: "postgres", name: "PostgreSQL", description: "Authoritative state store" },
  { key: "redis", name: "Redis", description: "Notification transport" },
] as const;

export function Dashboard({ children, embedded }: { children?: ReactNode; embedded?: boolean }) {
  const [status, setStatus] = useState<Status>({ kind: "loading" });
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let nextCheck: number;
    async function check() {
      try {
        const report = await fetchReadiness(controller.signal);
        if (!controller.signal.aborted) setStatus({ kind: "reported", at: new Date(), report });
      } catch {
        if (!controller.signal.aborted) setStatus({ kind: "unreachable", at: new Date() });
      }
      if (!controller.signal.aborted) nextCheck = window.setTimeout(check, 10000);
    }
    void check();
    return () => {
      controller.abort();
      window.clearTimeout(nextCheck);
    };
  }, [refresh]);

  const report = status.kind === "reported" ? status.report : undefined;
  const state = status.kind === "reported" ? status.report.status : status.kind;
  const headline = {
    loading: "Checking readiness",
    unreachable: "Control plane unreachable",
    ready: "System ready",
    unavailable: "Dependencies unavailable",
  }[state];
  const description = {
    loading: "Waiting for a response from the control plane.",
    unreachable: "Readiness could not be verified. Dependency status is unknown.",
    ready: "The control plane can reach PostgreSQL and Redis.",
    unavailable: "The control plane responded, but at least one dependency check failed.",
  }[state];

  const Content = embedded ? "div" : "main";
  return (
    <div className="shell">
      {!embedded && <header className="masthead">
        <span className="wordmark">NEXUS</span>
        <span className="milestone">M4 · Workflow workspace</span>
      </header>}
      <Content>
        <div className="title">
          <h1>System status</h1>
          <p>Live readiness for the local control plane.</p>
        </div>
        <section className="summary" aria-label="Control plane readiness">
          <div role="status" aria-atomic="true">
            <h2 className={state}><span className="dot" aria-hidden="true" />{headline}</h2>
            <p>{description}</p>
          </div>
          <button type="button" aria-disabled={status.kind === "loading"} onClick={() => {
            if (status.kind === "loading") return;
            setStatus({ kind: "loading" });
            setRefresh((value) => value + 1);
          }}>Refresh status</button>
        </section>
        <section className="dependencies" aria-labelledby="dependencies">
          <h2 id="dependencies">Dependencies</h2>
          <dl>
            {dependencies.map(({ key, name, description }) => {
              const check = report?.dependencies[key] ?? "unknown";
              return (
                <div className="dependency" key={key}>
                  <dt>{name}</dt>
                  <dd>{description}</dd>
                  <dd className={`indicator ${check}`}><span className="dot" aria-hidden="true" />
                    {{ up: "Reachable", down: "Unavailable", unknown: "Unknown" }[check]}
                  </dd>
                </div>
              );
            })}
          </dl>
        </section>
        {status.kind !== "loading" && (
          <p className="timestamp">Last checked <time dateTime={status.at.toISOString()}>
            {status.at.toLocaleTimeString()}
          </time></p>
        )}
        {children}
      </Content>
    </div>
  );
}
