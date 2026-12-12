import { useState } from "react";
import { handlerInput, type DraftTask, type Kind } from "./graphDraft";

export const kindLabels: Record<Kind, string> = {
  constant: "Constant JSON", add: "Add integers", collect: "Collect outputs", fail: "Synthetic failure",
};

export function isKind(value: string): value is Kind {
  return Object.hasOwn(kindLabels, value);
}

export function TaskPanel({ task, tasks, editable, onRename, onUpdate, onConnect, onDisconnect, onRemove }: {
  task: DraftTask;
  tasks: DraftTask[];
  editable: boolean;
  onRename: (id: string) => void;
  onUpdate: (edits: Partial<DraftTask>) => void;
  onConnect: (parent: string) => void;
  onDisconnect: (parent: string) => void;
  onRemove: () => void;
}) {
  const [name, setName] = useState(task.id);
  const [dependency, setDependency] = useState("");
  const parents = tasks.filter((node) => task.parents.includes(node.key));
  const choices = tasks.filter((node) => node.key !== task.key && !task.parents.includes(node.key));

  return (
    <div className="task-fields">
      <form className="field-row" onSubmit={(event) => { event.preventDefault(); onRename(name.trim()); }}>
        <label>Task ID<input value={name} maxLength={64} onChange={(event) => setName(event.target.value)} readOnly={!editable} /></label>
        {editable && <button disabled={name === task.id}>Rename</button>}
      </form>
      <label>Handler
        <select value={task.kind} disabled={!editable} onChange={(event) => {
          const kind = event.target.value;
          if (isKind(kind)) onUpdate({ kind, input: handlerInput(kind), collect: [] });
        }}>
          {Object.entries(kindLabels).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
        </select>
      </label>
      {task.kind === "constant" && (
        <label>JSON value<textarea rows={4} maxLength={65536} value={task.input} readOnly={!editable}
          onChange={(event) => onUpdate({ input: event.target.value })} spellCheck={false} /></label>
      )}
      {task.kind === "add" && (
        <label>Integer operands<input maxLength={160} value={task.input} readOnly={!editable}
          onChange={(event) => onUpdate({ input: event.target.value })} placeholder="1, 2, 3" /></label>
      )}
      <div>
        <h3>Dependencies</h3>
        {parents.length ? (
          <ul className="dependency-list">{parents.map((node) => (
            <li key={node.key}><code>{node.id}</code>{editable && (
              <button aria-label={`Disconnect ${node.id}`} onClick={() => onDisconnect(node.key)}>Remove</button>
            )}</li>
          ))}</ul>
        ) : <p>No prerequisites.</p>}
        {editable && choices.length > 0 && (
          <form className="field-row" onSubmit={(event) => {
            event.preventDefault();
            if (dependency) { onConnect(dependency); setDependency(""); }
          }}>
            <label>Prerequisite<select value={dependency} onChange={(event) => setDependency(event.target.value)}>
              <option value="">Select task</option>
              {choices.map((node) => <option key={node.key} value={node.key}>{node.id}</option>)}
            </select></label>
            <button disabled={!dependency}>Connect</button>
          </form>
        )}
      </div>
      {task.kind === "collect" && (
        <fieldset><legend>Collect outputs</legend>
          {parents.length ? parents.map((node) => (
            <label key={node.key} className="check"><input type="checkbox" disabled={!editable} checked={task.collect.includes(node.key)}
              onChange={(event) => onUpdate({ collect: event.target.checked
                ? [...task.collect, node.key] : task.collect.filter((key) => key !== node.key) })} />{node.id}</label>
          )) : <p>Connect a prerequisite to select its output.</p>}
        </fieldset>
      )}
      {editable && <button className="danger" onClick={onRemove}>Delete task</button>}
    </div>
  );
}
