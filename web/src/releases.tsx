import { Plus, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import type { OperatorSession } from "./auth";
import { ExecutionRequestList, useExecutionRequests } from "./execution-queue";
import { api, type CodeLink } from "./model";
import { ReleaseDelivery } from "./release-delivery";

type FileRecord = { path: string; sha256: string };
type Check = {
  id: string;
  outcome: "passed" | "failed" | "error";
  detail: string;
  actual_rows: number | null;
  actual_sha256: string | null;
  created_at: string;
};
type Release = {
  id: string;
  version: string;
  manifest_sha256: string;
  approved_at: string | null;
  authorization: {
    submitter: { id: string; username: string };
    submitted_at: string;
    approver: { id: string; username: string } | null;
    approved_manifest_sha256: string | null;
    legacy_approved_at: string | null;
  } | null;
  checks: Check[];
  manifest: {
    mapping?: { name: string; version: string } | null;
    quality_policy?: { name: string; version: string } | null;
    commit_sha: string;
    image_id: string;
    job: FileRecord;
    input_file: FileRecord;
    expected_file: FileRecord;
    expected_rows: number;
    requirements: { id: string; title: string; code_links: CodeLink[] }[];
  };
};

const checkLabels = { passed: "Passed", failed: "Failed", error: "Error" };

export function ReleasePanel({ featureId, revision, session, createRelease }: {
  featureId: string;
  revision: number;
  session: OperatorSession;
  createRelease: () => void;
}) {
  const [releases, setReleases] = useState<Release[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const queue = useExecutionRequests(featureId, "verification");
  const author = session.roles.includes("author");
  const approver = session.roles.includes("approver");
  const validator = session.roles.includes("validator");
  const operator = session.roles.includes("operator");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    api<Release[]>("/features/" + featureId + "/releases")
      .then((items) => { if (active) setReleases(items); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [featureId, revision, refresh, queue.resultVersion]);

  async function review(release: Release, action: "submit" | "approve") {
    setError("");
    setSaving(true);
    try {
      const reviewed = await api<Release>(
        "/releases/" + release.id + "/" + action, "POST",
        action === "approve" ? { manifest_sha256: release.manifest_sha256 } : undefined,
      );
      setReleases((items) => items.map((item) => item.id === reviewed.id ? reviewed : item));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="release-heading">
      <div className="section-heading">
        <h2 id="release-heading">Release candidates</h2>
        <div className="release-actions">
          <button className="icon-button" aria-label="Refresh verification history"
            disabled={loading || saving} onClick={() => { queue.refresh(); setRefresh((count) => count + 1); }}>
            <RefreshCw size={15} />
          </button>
          {author && <button className="button primary" onClick={createRelease}><Plus size={16} /> New Release</button>}
        </div>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {queue.error && <p className="error" role="alert">{queue.error}</p>}
      {loading && <p className="muted" role="status">Loading releases…</p>}
      {!loading && !error && releases.length === 0 && (
        <p className="empty-panel">No release candidates yet.</p>
      )}
      {releases.map((release) => {
        const authorization = release.authorization;
        const approved = authorization?.approver && release.approved_at
          && authorization.approved_manifest_sha256 === release.manifest_sha256;
        const priorApproval = authorization ? authorization.legacy_approved_at : release.approved_at;
        const requests = queue.items.filter((item) => item.release_id === release.id);
        return (
          <details className="panel release-card" key={release.id}>
            <summary>
              <strong>{release.version}</strong>
              <span className={"status " + (approved ? "status-complete" : "status-todo")}>
                {approved ? "Approved for verification" : authorization ? "Awaiting approval" : "Needs submission"}
              </span>
            </summary>
            <dl className="manifest-files">
              <dt>Release ID</dt><dd className="code">{release.id}</dd>
              <dt>Git commit</dt><dd className="code">{release.manifest.commit_sha}</dd>
              {release.manifest.mapping && (
                <><dt>Mapping</dt><dd>{release.manifest.mapping.name} · {release.manifest.mapping.version}</dd></>
              )}
              {release.manifest.quality_policy && (
                <><dt>Quality policy</dt><dd>{release.manifest.quality_policy.name} · {release.manifest.quality_policy.version}</dd></>
              )}
              <dt>Job</dt><dd className="code">{release.manifest.job.path}</dd>
              <dt>Input</dt><dd className="code">{release.manifest.input_file.path}</dd>
              <dt>Expected output</dt>
              <dd>{release.manifest.expected_file.path} · {release.manifest.expected_rows} rows</dd>
              <dt>Runtime image</dt><dd className="code">{release.manifest.image_id}</dd>
              <dt>Manifest SHA-256</dt><dd className="code">{release.manifest_sha256}</dd>
              {authorization && (
                <><dt>Submitted by</dt><dd>{authorization.submitter.username} · {new Date(authorization.submitted_at).toLocaleString()}</dd></>
              )}
              {authorization?.approver && release.approved_at && (
                <><dt>Approved by</dt><dd>{authorization.approver.username} · {new Date(release.approved_at).toLocaleString()}</dd></>
              )}
              {priorApproval && (
                <><dt>Prior approval</dt><dd>{new Date(priorApproval).toLocaleString()}</dd></>
              )}
            </dl>
            <details className="manifest-detail">
              <summary>Review full manifest</summary>
              <pre className="code">{JSON.stringify(release.manifest, null, 2)}</pre>
            </details>
            {!authorization && author && (
              <button className="button secondary" disabled={saving || loading} onClick={() => void review(release, "submit")}>
                Submit for Independent Approval
              </button>
            )}
            {authorization && !authorization.approver && approver && authorization.submitter.id !== session.id && (
              <button className="button secondary" disabled={saving || loading} onClick={() => void review(release, "approve")}>
                Approve for Verification
              </button>
            )}
            {(requests.length > 0 || approved && validator) && (
              <div className="verification-history">
                <h3>Verification requests</h3>
                {approved && validator && (
                  <div><button className="button primary" disabled={queue.saving || requests.some((item) =>
                    item.state === "queued" || item.state === "running"
                  )} onClick={() => void queue.submit("/releases/" + release.id + "/verification-requests")}>
                    Queue Fixture Verification
                  </button></div>
                )}
                <ExecutionRequestList items={requests} busy={queue.saving}
                  cancel={validator ? queue.cancel : undefined} />
              </div>
            )}
            {release.checks.length > 0 && (
              <div className="verification-history">
                <h3>Verification history</h3>
                {release.checks.map((check) => (
                  <div className="subtask item-heading" key={check.id}>
                    <div>
                      <p>{check.detail}</p>
                      <p className="muted">
                        {new Date(check.created_at).toLocaleString()}
                        {check.actual_rows !== null && " · " + check.actual_rows + " rows"}
                      </p>
                    </div>
                    <span className={"status status-" + check.outcome}>{checkLabels[check.outcome]}</span>
                  </div>
                ))}
              </div>
            )}
            <ReleaseDelivery releaseId={release.id} canPublish={author} canPromote={operator}
              verified={Boolean(approved) && release.checks.some((check) => check.outcome === "passed")} />
          </details>
        );
      })}
    </section>
  );
}
