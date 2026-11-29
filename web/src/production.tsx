import { RefreshCw, Rocket } from "lucide-react";
import { useEffect, useState } from "react";
import { TablePreview } from "./data-preview";
import { ExecutionRequestList, useExecutionRequests } from "./execution-queue";
import { api } from "./model";
import { PipelineRunList, type Batch, type PipelineRun } from "./pipeline";
import { ScheduleWorkbench } from "./schedule";

type Deployment = {
  id: number;
  release_id: string;
  version: string;
  verification_id: string;
  tag: string;
  tag_sha: string;
  commit_sha: string;
  manifest_sha256: string;
  deployed_by: string;
  deployed_at: string;
};

type Production = {
  active_deployment_id: number | null;
  deployments: Deployment[];
  promoted_releases: { id: string; version: string }[];
  batches: Batch[];
  runs: PipelineRun[];
  latest_published_run_id: number | null;
};

export function ProductionPipeline({ featureId, operator }: { featureId: string; operator: boolean }) {
  const [data, setData] = useState<Production | null>(null);
  const [releaseId, setReleaseId] = useState("");
  const [batchId, setBatchId] = useState("");
  const [historicalRun, setHistoricalRun] = useState<number | null>(null);
  const [revision, setRevision] = useState(0);
  const [deploying, setDeploying] = useState(false);
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const [error, setError] = useState("");
  const queue = useExecutionRequests(featureId, "production");
  const endpoint = "/features/" + featureId + "/production";

  useEffect(() => {
    let live = true;
    api<Production>(endpoint)
      .then((result) => { if (live) setData(result); })
      .catch((failure: Error) => { if (live) setError(failure.message); });
    return () => { live = false; };
  }, [endpoint, revision, queue.resultVersion]);

  const deployment = data?.deployments.find((item) => item.id === data.active_deployment_id);
  const selected = data?.promoted_releases.find((item) => item.id === releaseId)
    ?? data?.promoted_releases[0];
  const batch = data?.batches.find((item) => item.id === batchId) ?? data?.batches[0];
  const latest = data?.latest_published_run_id;
  const displayedRun = historicalRun ?? latest;
  const activeRequest = queue.items.some((item) =>
    item.deployment_id === deployment?.id && item.batch_id === batch?.id
    && (item.state === "queued" || item.state === "running"),
  );

  function refresh() {
    setError("");
    setRevision((value) => value + 1);
    queue.refresh();
  }

  async function activate() {
    if (!selected) return;
    setError("");
    setDeploying(true);
    try {
      await api<Deployment>(endpoint + "/deployments", "POST", { release_id: selected.id });
      setHistoricalRun(null);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setRevision((value) => value + 1);
      setDeploying(false);
    }
  }

  return (
    <section aria-labelledby="production-heading">
      <div className="section-heading">
        <h2 id="production-heading">Production execution</h2>
        <button className="icon-button" aria-label="Refresh production" disabled={deploying}
          onClick={refresh}><RefreshCw size={15} /></button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {queue.error && <p className="error" role="alert">{queue.error}</p>}
      {!data && !error && <p className="muted" role="status">Loading production deployments…</p>}
      {data && (
        <>
          <section className="panel" aria-labelledby="active-deployment">
            <div className="item-heading">
              <h3 id="active-deployment">Active deployment</h3>
              {deployment && <span className="status status-complete">Active</span>}
            </div>
            {deployment ? (
              <dl className="manifest-files">
                <dt>Deployment</dt><dd>#{deployment.id} · {deployment.version}</dd>
                <dt>Production tag</dt><dd className="code">{deployment.tag}</dd>
                <dt>Commit</dt><dd className="code">{deployment.commit_sha}</dd>
                <dt>Activated by</dt><dd>{deployment.deployed_by} · {new Date(deployment.deployed_at).toLocaleString()}</dd>
              </dl>
            ) : <p className="muted">No active deployment.</p>}
            {operator && (selected ? (
              <div className="production-action">
                <label className="pipeline-control">Promoted release
                  <select value={selected.id} onChange={(event) => setReleaseId(event.target.value)} disabled={deploying}>
                    {data.promoted_releases.map((release) => (
                      <option value={release.id} key={release.id}>{release.version}</option>
                    ))}
                  </select>
                </label>
                <button className="button primary" disabled={deploying || queue.saving || selected.id === deployment?.release_id}
                  onClick={() => void activate()}>
                  <Rocket size={16} /> {deploying ? "Checking production tag…" : "Activate in Production"}
                </button>
              </div>
            ) : <p className="muted">Promote a release in Releases to activate it here.</p>)}
          </section>

          <details className="panel manifest-detail" onToggle={(event) => setScheduleOpen(event.currentTarget.open)}>
            <summary>Production schedule</summary>
            {scheduleOpen && (
              <ScheduleWorkbench featureId={featureId} editable={operator}
                production={{ batches: data.batches, deployment: deployment ?? null }} />
            )}
          </details>

          <div className="pipeline-data">
            <section className="panel" aria-labelledby="production-source">
              <h3 id="production-source">Source batch</h3>
              {batch ? (
                <>
                  <label className="pipeline-control">Landed batch
                    <select value={batch.id} onChange={(event) => setBatchId(event.target.value)}>
                      {data.batches.map((item) => (
                        <option value={item.id} key={item.id}>{item.filename} · {item.sha256.slice(0, 8)}</option>
                      ))}
                    </select>
                  </label>
                  <TablePreview key={batch.id} path={"/pipeline/batches/" + batch.id + "/preview"} label="Production source batch" />
                  {operator && deployment && (
                    <button className="button primary task-action" disabled={deploying || queue.saving || activeRequest}
                      onClick={() => void queue.submit(endpoint + "/requests", { deployment_id: deployment.id, batch_id: batch.id })}>
                      Queue Production Run
                    </button>
                  )}
                </>
              ) : <p className="muted">Land a CSV batch in Ingestion or Pipeline.</p>}
            </section>
            <section className="panel" aria-labelledby="production-output">
              <h3 id="production-output">Production output</h3>
              {displayedRun ? (
                <>
                  <p className="muted">Run #{displayedRun}{displayedRun === latest && " · active deployment"}</p>
                  {historicalRun !== null && historicalRun !== latest && (
                    <button className="button secondary" onClick={() => setHistoricalRun(null)}>View Active Output</button>
                  )}
                  <TablePreview key={displayedRun} path={"/pipeline/runs/" + displayedRun + "/output"} label="Production output" />
                </>
              ) : <p className="muted">A successful run on the active deployment publishes output here.</p>}
            </section>
          </div>

          <section className="panel" aria-labelledby="production-requests">
            <h3 id="production-requests">Production requests</h3>
            {queue.items.length === 0 && <p className="muted">No production requests yet.</p>}
            <ExecutionRequestList items={queue.items} busy={queue.saving} cancel={operator ? queue.cancel : undefined} />
          </section>
          <div className="section-heading"><h3>Production runs</h3></div>
          <PipelineRunList featureId={featureId} runs={data.runs} operator={operator} refresh={refresh} openOutput={(id) => {
            setHistoricalRun(id);
            document.getElementById("production-output")?.scrollIntoView({ block: "start" });
          }} />

          {data.deployments.length > 0 && <section className="panel" aria-labelledby="deployment-history">
            <h3 id="deployment-history">Deployment history</h3>
            {data.deployments.map((item) => (
              <details className="subtask manifest-detail" key={item.id}>
                <summary>Deployment #{item.id} · {item.version}{item.id === deployment?.id && " · Active"}</summary>
                <dl className="manifest-files">
                  <dt>Activated by</dt><dd>{item.deployed_by} · {new Date(item.deployed_at).toLocaleString()}</dd>
                  <dt>Git tag SHA</dt><dd className="code">{item.tag_sha}</dd>
                  <dt>Git commit</dt><dd className="code">{item.commit_sha}</dd>
                  <dt>Manifest SHA-256</dt><dd className="code">{item.manifest_sha256}</dd>
                  <dt>Verification check</dt><dd className="code">{item.verification_id}</dd>
                </dl>
              </details>
            ))}
          </section>}
        </>
      )}
    </section>
  );
}
