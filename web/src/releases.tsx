import { Plus, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type CodeLink } from "./model";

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

export function ReleasePanel({ featureId, revision, createRelease }: {
  featureId: string;
  revision: number;
  createRelease: () => void;
}) {
  const [releases, setReleases] = useState<Release[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [approving, setApproving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    api<Release[]>("/features/" + featureId + "/releases")
      .then((items) => { if (active) setReleases(items); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [featureId, revision, refresh]);

  async function approve(release: Release) {
    setError("");
    setApproving(true);
    try {
      const reviewed = await api<Release>("/releases/" + release.id + "/approve", "POST", {
        manifest_sha256: release.manifest_sha256,
      });
      setReleases((items) => items.map((item) => item.id === reviewed.id ? reviewed : item));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setApproving(false);
    }
  }

  return (
    <section aria-labelledby="release-heading">
      <div className="section-heading">
        <h2 id="release-heading">Release candidates</h2>
        <div className="release-actions">
          <button className="icon-button" aria-label="Refresh verification history"
            disabled={loading || approving} onClick={() => setRefresh((count) => count + 1)}>
            <RefreshCw size={15} />
          </button>
          <button className="button primary" onClick={createRelease}><Plus size={16} /> New Release</button>
        </div>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p className="muted" role="status">Loading releases…</p>}
      {!loading && !error && releases.length === 0 && (
        <p className="empty-panel">Create a candidate to pin a Git commit and its verification files.</p>
      )}
      {releases.map((release) => (
        <details className="panel release-card" key={release.id}>
          <summary>
            <strong>{release.version}</strong>
            <span className={"status " + (release.approved_at ? "status-complete" : "status-todo")}>
              {release.approved_at ? "Approved for verification" : "Draft"}
            </span>
          </summary>
          <dl className="manifest-files">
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
          </dl>
          <details className="manifest-detail">
            <summary>Review full manifest</summary>
            <pre className="code">{JSON.stringify(release.manifest, null, 2)}</pre>
          </details>
          {release.approved_at ? (
            <div className="verification-history">
              <h3>Verification history</h3>
              {release.checks.length === 0 && (
                <p className="muted">Run the local verifier with this release ID.</p>
              )}
              <code className="git-digest">{release.id}</code>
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
          ) : (
            <button className="button secondary" disabled={approving || loading} onClick={() => void approve(release)}>
              Approve for Verification
            </button>
          )}
        </details>
      ))}
    </section>
  );
}
