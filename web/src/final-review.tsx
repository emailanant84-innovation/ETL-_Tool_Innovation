import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError, outcomes, taskStates, type Finding } from "./model";
import { snapshotLabel, type SnapshotRef } from "./snapshot-queries";

type Result = {
  outcome: keyof typeof outcomes;
  recorded_at: string;
  detail: string;
  snapshot: SnapshotRef | null;
  snapshot_sha256: string | null;
};
type Check = {
  id: string;
  title: string;
  kind: "manual" | "python" | "pyspark" | "sql";
  requirement_ids: string[];
  code_revision: string | null;
  evidence: Result | null;
};
type Evidence = {
  requirements: { id: string; story_title: string; title: string }[];
  checks: Check[];
  findings: Finding[];
};
type Signoff = { id: string; reviewed_by: string; created_at: string; evidence_sha256: string; note: string };
type SignedEvidence = Signoff & { evidence: Evidence };
type Workspace = {
  state: "pending" | "ready" | "signed_off" | "review_required" | "legacy";
  evidence_sha256: string;
  evidence: Evidence;
  readiness: {
    requirements: number;
    uncovered_requirements: number;
    checks_without_results: number;
    failed_checks: number;
    blocked_checks: number;
    open_findings: number;
    ready: boolean;
  };
  signoffs: Signoff[];
};
const labels = {
  pending: ["Awaiting evidence", "todo"],
  ready: ["Ready for sign-off", "complete"],
  signed_off: ["Signed off", "complete"],
  review_required: ["Review required", "in_progress"],
  legacy: ["Previously marked complete", "in_progress"],
};
const kinds = { manual: "Manual script", python: "Python", pyspark: "PySpark", sql: "SQL" };

function EvidenceList({ evidence, openRequirement, openFinding }: {
  evidence: Evidence;
  openRequirement: (id: string) => void;
  openFinding: (id: string) => void;
}) {
  const checksByRequirement = new Map<string, Check[]>();
  for (const check of evidence.checks) {
    for (const id of check.requirement_ids) {
      const checks = checksByRequirement.get(id) ?? [];
      checks.push(check);
      checksByRequirement.set(id, checks);
    }
  }
  return <>
    <section className="mapping-form">
      <h4>Requirement coverage</h4>
      {!evidence.requirements.length && <p className="muted">Add a technical requirement to start validation.</p>}
      {evidence.requirements.map((requirement) => {
        const checks = checksByRequirement.get(requirement.id) ?? [];
        return <div className="subtask" key={requirement.id}>
          <p className="muted">{requirement.story_title}</p>
          <button className="link-button" onClick={() => openRequirement(requirement.id)}>{requirement.title}</button>
          {!checks.length && <p className="muted">No linked validation.</p>}
          {checks.map((check) => {
            const result = check.evidence;
            return <details className="manifest-detail" key={check.id}>
              <summary>{kinds[check.kind]} · {check.title}{" "}
                <span className={"status status-" + (result?.outcome ?? "todo")}>
                  {result ? outcomes[result.outcome] : "Awaiting result"}
                </span>
              </summary>
              {check.code_revision && <p className="muted">{check.code_revision}</p>}
              {result && <>
                <p className="muted">{new Date(result.recorded_at).toLocaleString()}
                  {result.snapshot && " · " + snapshotLabel(result.snapshot)}</p>
                {result.detail && <p className="description">{result.detail}</p>}
                {result.snapshot_sha256 && <dl className="manifest-files">
                  <dt>Snapshot SHA-256</dt><dd className="code">{result.snapshot_sha256}</dd>
                </dl>}
              </>}
            </details>;
          })}
        </div>;
      })}
    </section>
    <section className="mapping-form">
      <h4>Finding status</h4>
      {!evidence.findings.length && <p className="muted">No findings recorded.</p>}
      {evidence.findings.map((finding) => <div className="subtask item-heading" key={finding.id}>
        <div>
          <button className="link-button" onClick={() => openFinding(finding.id)}>{finding.title}</button>
          {finding.description && <p className="description">{finding.description}</p>}
        </div>
        <span className={"status status-" + finding.status}>{taskStates[finding.status]}</span>
      </div>)}
    </section>
  </>;
}

export function FinalReview({ featureId, taskId, validator, revision, syncFeature, openRequirement, openFinding }: {
  featureId: string;
  taskId: string;
  validator: boolean;
  revision: number;
  syncFeature: () => Promise<void>;
  openRequirement: (id: string) => void;
  openFinding: (id: string) => void;
}) {
  const [workspace, setWorkspace] = useState<Workspace>();
  const [selected, setSelected] = useState<SignedEvidence>();
  const [note, setNote] = useState("");
  const [refreshing, setRefreshing] = useState(true);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const endpoint = "/features/" + featureId + "/final-review";

  useEffect(() => {
    let active = true;
    setRefreshing(true);
    api<Workspace>(endpoint).then((data) => {
      if (!active) return;
      setWorkspace(data);
      setError("");
    }).catch((failure: Error) => {
      if (active) setError(failure.message);
    }).finally(() => { if (active) setRefreshing(false); });
    return () => { active = false; };
  }, [endpoint, revision, reload]);

  async function changeReview(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (!workspace) return;
    setBusy(true);
    setActionError("");
    try {
      if (event) {
        await api(endpoint + "/signoffs", "POST", { evidence_sha256: workspace.evidence_sha256, note });
        setNote("");
      } else {
        await api("/validation-tasks/" + taskId + "/status", "PATCH", { status: "in_progress" });
      }
      await syncFeature();
    } catch (failure) {
      setActionError((failure as Error).message);
      if (failure instanceof ApiError && failure.status === 409) void syncFeature().catch(() => {});
      setReload((value) => value + 1);
    } finally {
      setBusy(false);
    }
  }

  async function showSignedEvidence(id: string) {
    setBusy(true);
    setActionError("");
    try {
      setSelected(await api<SignedEvidence>(endpoint + "/signoffs/" + id));
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const [label, style] = workspace ? labels[workspace.state] : ["", ""];
  const readiness = workspace?.readiness;
  const latest = workspace?.signoffs[0];
  const signed = workspace?.state === "signed_off";
  const details = { openRequirement, openFinding };

  return <div className="mapping-form final-review">
    <div className="item-heading">
      {workspace && <span className={"status status-" + style}>{label}</span>}
      <button className="button secondary" disabled={refreshing || busy} onClick={() => {
        setActionError("");
        setRefreshing(true);
        void syncFeature().catch((failure: Error) => {
          setActionError(failure.message);
          setReload((value) => value + 1);
        });
      }}>Refresh Final Review</button>
    </div>
    {(error || actionError) && <p className="error" role="alert">{error || actionError}</p>}
    {refreshing && <p className="muted" role="status">Loading Final Review…</p>}
    {workspace && readiness && <>
      {workspace.state === "legacy" && <p className="muted">Review the current evidence to record a sign-off.</p>}
      {signed && latest && <p>Reviewed by {latest.reviewed_by} · {new Date(latest.created_at).toLocaleString()}</p>}
      {!!readiness.requirements && <p>
        {readiness.requirements - readiness.uncovered_requirements} of {readiness.requirements} technical requirements have linked validation
      </p>}
      {!readiness.ready && <ul className="review-blockers" aria-label="Sign-off blockers">
        {!readiness.requirements && <li>At least one technical requirement is needed.</li>}
        {!!readiness.uncovered_requirements && <li>Requirements awaiting validation links ({readiness.uncovered_requirements})</li>}
        {!!readiness.checks_without_results && <li>Validations awaiting a result ({readiness.checks_without_results})</li>}
        {!!readiness.failed_checks && <li>Failed validations ({readiness.failed_checks})</li>}
        {!!readiness.blocked_checks && <li>Blocked validations ({readiness.blocked_checks})</li>}
        {!!readiness.open_findings && <li>Unresolved findings ({readiness.open_findings})</li>}
      </ul>}
      <EvidenceList evidence={workspace.evidence} {...details} />
      {validator && (signed
        ? <div><button className="button secondary" disabled={refreshing || busy || Boolean(error)}
          onClick={() => void changeReview()}>Reopen Review</button></div>
        : <form className="mapping-form" onSubmit={(event) => void changeReview(event)}>
          <label>Sign-off note (optional)
            <textarea rows={2} maxLength={500} value={note} onChange={(event) => setNote(event.target.value)} disabled={busy} />
          </label>
          <div><button className="button primary" disabled={refreshing || busy || Boolean(error) || !readiness.ready}>
            Sign Off
          </button></div>
        </form>)}
      {workspace.signoffs.length > 0 && <section className="mapping-form">
        <h4>Sign-off history</h4>
        {workspace.signoffs.map((item) => <div className="subtask item-heading" key={item.id}>
          <div>
            <p>{item.reviewed_by} · {new Date(item.created_at).toLocaleString()}</p>
            {item.note && <p className="description">{item.note}</p>}
          </div>
          <button className="button secondary" disabled={busy} onClick={() => void showSignedEvidence(item.id)}>View signed evidence</button>
        </div>)}
        {selected && <section className="mapping-form review-history">
          <div className="item-heading">
            <h5>Evidence signed by {selected.reviewed_by} · {new Date(selected.created_at).toLocaleString()}</h5>
            <button className="button secondary" onClick={() => setSelected(undefined)}>Close signed evidence</button>
          </div>
          <EvidenceList evidence={selected.evidence} {...details} />
          <dl className="manifest-files"><dt>Evidence SHA-256</dt><dd className="code">{selected.evidence_sha256}</dd></dl>
        </section>}
      </section>}
    </>}
  </div>;
}
