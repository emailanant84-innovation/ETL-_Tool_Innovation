import { Plus, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { TablePreview } from "./data-preview";
import { versionLabel, type Version } from "./mapping-select";
import { api, type Requirement } from "./model";

const kinds = { required: "Required value", unique: "Unique value", allowed_values: "Allowed text values", min_rows: "Minimum row count" };
const states = { open: "Open", in_progress: "In Progress", resolved: "Resolved" };

type Rule = {
  key: string;
  title: string;
  kind: keyof typeof kinds;
  severity: "warning" | "blocking";
  column: string | null;
  minimum: number | null;
  allowed_values: string[];
  requirement_id: string | null;
};

type Policy = Version & { rules: Rule[] };
type FindingState = keyof typeof states;
type Result = {
  id: string;
  pipeline_run_id: number;
  deployment_id: number | null;
  rule_key: string;
  rule_title: string;
  severity: Rule["severity"];
  requirement_id: string | null;
  violations: number;
  sample_rows: number[];
  detail: string;
  finding_state: FindingState | null;
  assignee: string;
  note: string;
  revision: number;
  raw_dataset_id: string | null;
  curated_dataset_id: string | null;
  output_sha256: string;
  release_version: string;
  policy_name: string;
  policy_version: string;
  run_status: "failed" | "succeeded";
};

const newRule: Rule = {
  key: "", title: "", kind: "required", severity: "blocking", column: "",
  minimum: null, allowed_values: [], requirement_id: null,
};

function PolicyEditor({ from, requirements, busy, save, close }: {
  from: Policy | null;
  requirements: Requirement[];
  busy: boolean;
  save: (data: object) => void;
  close: () => void;
}) {
  const [rules, setRules] = useState(from?.rules ?? [newRule]);
  function change(index: number, patch: Partial<Rule>) {
    setRules((items) => items.map((item, i) => i === index ? { ...item, ...patch } : item));
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save({ ...Object.fromEntries(new FormData(event.currentTarget)), rules });
  }
  return (
    <form className="panel mapping-form" onSubmit={submit}>
      <h3>New quality policy version</h3>
      <div className="form-grid">
        <label>Name<input name="name" required maxLength={120} defaultValue={from?.name} /></label>
        <label>Version<input name="version" required maxLength={48} /></label>
      </div>
      {rules.map((rule, index) => (
        <fieldset className="mapping-field" key={index}>
          <legend>Rule {index + 1}</legend>
          <div className="form-grid">
            <label>Rule key<input required maxLength={64} placeholder="require-customer-id" value={rule.key}
              onChange={(event) => change(index, { key: event.target.value })} /></label>
            <label>Rule title<input required maxLength={120} value={rule.title}
              onChange={(event) => change(index, { title: event.target.value })} /></label>
            <label>Check<select value={rule.kind} onChange={(event) => {
              const kind = event.target.value as Rule["kind"];
              change(index, { kind, column: kind === "min_rows" ? null : "", minimum: kind === "min_rows" ? 1 : null, allowed_values: [] });
            }}>
              {Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <label>Publication effect<select value={rule.severity}
              onChange={(event) => change(index, { severity: event.target.value as Rule["severity"] })}>
              <option value="blocking">Block on failure</option>
              <option value="warning">Create warning</option>
            </select></label>
            {rule.kind === "min_rows" ? (
              <label>Minimum rows<input required type="number" min={1} max={10000} value={rule.minimum ?? ""}
                onChange={(event) => change(index, { minimum: Number(event.target.value) })} /></label>
            ) : (
              <label>Output column<input required maxLength={160} value={rule.column ?? ""}
                onChange={(event) => change(index, { column: event.target.value })} /></label>
            )}
            <label>Technical requirement<select value={rule.requirement_id ?? ""}
              onChange={(event) => change(index, { requirement_id: event.target.value || null })}>
              <option value="">No linked requirement</option>
              {requirements.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
            </select></label>
          </div>
          {rule.kind === "allowed_values" && (
            <label>Allowed text values (one per line)<textarea required rows={3} value={rule.allowed_values.join("\n")}
              onChange={(event) => change(index, { allowed_values: event.target.value.split("\n") })} /></label>
          )}
          <button type="button" className="icon-button" aria-label={"Remove rule " + (index + 1)}
            disabled={rules.length === 1} onClick={() => setRules((items) => items.filter((_, i) => i !== index))}>
            <Trash2 size={14} />
          </button>
        </fieldset>
      ))}
      <div className="mapping-actions">
        <button type="button" className="button secondary" disabled={rules.length >= 50}
          onClick={() => setRules((items) => [...items, newRule])}><Plus size={14} /> Add Rule</button>
        <button type="button" className="button secondary" onClick={close} disabled={busy}>Cancel</button>
        <button className="button primary" disabled={busy}>Save Quality Policy</button>
      </div>
    </form>
  );
}

function FindingForm({ result, save, busy }: { result: Result; save: (payload: object) => void; busy: boolean }) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save({ ...Object.fromEntries(new FormData(event.currentTarget)), revision: result.revision });
  }
  return (
    <form className="mapping-form finding-form" onSubmit={submit}>
      <div className="form-grid">
        <label>Finding status<select name="finding_state" defaultValue={result.finding_state ?? "open"}>
          {Object.entries(states).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label>Assignee<input name="assignee" maxLength={120} defaultValue={result.assignee} /></label>
      </div>
      <label>Review note<textarea name="note" rows={3} maxLength={5000} defaultValue={result.note} /></label>
      <div><button className="button primary" disabled={busy}>Save Finding</button></div>
    </form>
  );
}

function ResultCard({ result, title, openRequirement, openDataset, save, busy, canTriage }: {
  result: Result;
  title: string | undefined;
  openRequirement: (id: string) => void;
  openDataset: (id: string) => void;
  save: (id: string, payload: object) => void;
  busy: boolean;
  canTriage: boolean;
}) {
  const [showEvidence, setShowEvidence] = useState(false);
  return (
    <details className="panel release-card quality-result">
      <summary>
        <strong>{result.rule_title} · Run #{result.pipeline_run_id}</strong>
        <span className={"status " + (!result.finding_state || result.finding_state === "resolved" ? "status-complete" : "status-todo")}>
          {result.finding_state ? states[result.finding_state] : "Passed"}
        </span>
      </summary>
      <p className="description">{result.detail}</p>
      <dl className="manifest-files">
        <dt>Policy</dt><dd>{result.policy_name} · {result.policy_version}</dd>
        <dt>Rule key</dt><dd className="code">{result.rule_key}</dd>
        <dt>Severity</dt><dd>{result.severity === "blocking" ? "Blocking" : "Warning"}</dd>
        <dt>Release</dt><dd>{result.release_version}</dd>
        {result.deployment_id && <><dt>Production deployment</dt><dd>#{result.deployment_id}</dd></>}
        <dt>Candidate SHA-256</dt><dd className="code">{result.output_sha256}</dd>
        {!canTriage && result.assignee && <><dt>Assignee</dt><dd>{result.assignee}</dd></>}
        {!canTriage && result.note && <><dt>Review note</dt><dd>{result.note}</dd></>}
        {result.sample_rows.length > 0 && <><dt>Sample row positions</dt><dd>{result.sample_rows.join(", ")}</dd></>}
      </dl>
      <div className="mapping-actions">
        {result.requirement_id && (
          <button className="button secondary" onClick={() => openRequirement(result.requirement_id!)}>
            {title ?? "Linked requirement"}
          </button>
        )}
        {result.raw_dataset_id && (
          <button className="button secondary" onClick={() => openDataset(result.raw_dataset_id!)}>Raw Snapshot</button>
        )}
        {result.curated_dataset_id && (
          <button className="button secondary" onClick={() => openDataset(result.curated_dataset_id!)}>Curated Snapshot</button>
        )}
        {result.sample_rows.length > 0 && (
          <button className="button secondary" aria-expanded={showEvidence}
            onClick={() => setShowEvidence((visible) => !visible)}>Sample Evidence</button>
        )}
      </div>
      {showEvidence && <TablePreview path={"/quality/results/" + result.id + "/evidence"} label="Candidate evidence" />}
      {canTriage && result.finding_state && <FindingForm key={result.revision} result={result} busy={busy} save={(payload) => save(result.id, payload)} />}
    </details>
  );
}

export function QualityWorkbench({ featureId, requirements, openDataset, openRequirement, canAuthor, canTriage }: {
  featureId: string;
  requirements: Requirement[];
  openDataset: (id: string) => void;
  openRequirement: (id: string) => void;
  canAuthor: boolean;
  canTriage: boolean;
}) {
  const [policies, setPolicies] = useState<Policy[]>([]);
  const [results, setResults] = useState<Result[]>([]);
  const [edit, setEdit] = useState<{ from: Policy | null } | null>(null);
  const [filter, setFilter] = useState<"findings" | "passed" | FindingState>("findings");
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const base = "/features/" + featureId + "/quality";

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([api<Policy[]>(base + "/policies"), api<Result[]>(base + "/results")])
      .then(([versions, checks]) => {
        if (active) { setPolicies(versions); setResults(checks); }
      })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [base, refresh]);

  async function savePolicy(payload: object) {
    setBusy(true);
    setError("");
    try {
      const policy = await api<Policy>(base + "/policies", "POST", payload);
      setPolicies((items) => [policy, ...items]);
      setEdit(null);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function saveFinding(id: string, payload: object) {
    setBusy(true);
    setError("");
    try {
      const update = await api<Partial<Result>>("/quality/results/" + id + "/triage", "PATCH", payload);
      setResults((items) => items.map((item) => item.id === id ? { ...item, ...update } : item));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const visible = results.filter((item) => filter === "findings" ? item.finding_state !== null
    : filter === "passed" ? item.finding_state === null : item.finding_state === filter);

  return (
    <section aria-labelledby="quality-heading">
      <div className="section-heading">
        <h2 id="quality-heading">Quality policies</h2>
        {canAuthor && <button className="button primary" disabled={!!edit || loading} onClick={() => setEdit({ from: null })}>
          <Plus size={15} /> New Policy
        </button>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p className="muted" role="status">Loading quality results…</p>}
      {edit && <PolicyEditor from={edit.from} requirements={requirements} busy={busy}
        save={(payload) => void savePolicy(payload)} close={() => { setError(""); setEdit(null); }} />}
      {!loading && !policies.length && <p className="empty-panel">No quality policies yet.</p>}
      {policies.map((policy) => (
        <details className="panel release-card quality-result" key={policy.id}>
          <summary><strong>{versionLabel(policy)}</strong><span className="muted">{policy.rules.length} rules</span></summary>
          <ul>{policy.rules.map((rule) => <li key={rule.key}>{rule.title} · {kinds[rule.kind]} · {rule.severity}</li>)}</ul>
          {canAuthor && <button className="button secondary" disabled={!!edit} onClick={() => setEdit({ from: policy })}>Create Policy Version</button>}
        </details>
      ))}

      <div className="section-heading">
        <h3>Quality findings</h3>
        <button className="icon-button" aria-label="Refresh findings" disabled={loading || busy}
          onClick={() => { setError(""); setRefresh((value) => value + 1); }}><RefreshCw size={15} /></button>
      </div>
      <label className="pipeline-control quality-filter">Show
        <select value={filter} onChange={(event) => setFilter(event.target.value as typeof filter)}>
          <option value="findings">All findings</option>
          {Object.entries(states).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          <option value="passed">Passed checks</option>
        </select>
      </label>
      {!loading && !visible.length && <p className="empty-panel">No matching quality results.</p>}
      {visible.map((item) => <ResultCard key={item.id} result={item}
        title={requirements.find((requirement) => requirement.id === item.requirement_id)?.title}
        openRequirement={openRequirement} openDataset={openDataset} busy={busy} canTriage={canTriage}
        save={(id, payload) => void saveFinding(id, payload)} />)}
    </section>
  );
}
