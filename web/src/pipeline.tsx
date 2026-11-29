import { RefreshCw, Upload } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { TablePreview } from "./data-preview";
import { ExecutionRequestList, useExecutionRequests } from "./execution-queue";
import { api } from "./model";
import { PipelineRunFlow } from "./pipeline-run-flow";
import { StopRunButton } from "./stop-run";

export type Batch = { id: string; filename: string; sha256: string; row_count: number };
export type PipelineRun = {
  id: number;
  batch_id: string;
  release_id: string;
  release_version: string;
  verification_id: string;
  deployment_id: number | null;
  input_sha256: string;
  manifest_sha256: string;
  commit_sha: string;
  image_id: string;
  started_at: string;
  finished_at: string | null;
  status: "running" | "stopping" | "stopped" | "succeeded" | "failed" | "interrupted";
  detail: string;
  output_rows: number | null;
  output_sha256: string | null;
  mapping_version: string | null;
  can_stop: boolean;
  stop_requested_by: string | null;
  stop_requested_at: string | null;
};
type Pipeline = {
  batches: Batch[];
  runs: PipelineRun[];
  latest_published_run_id: number | null;
  eligible_releases: { id: string; version: string }[];
};
const statusLabels = {
  running: "Running",
  stopping: "Stopping",
  stopped: "Stopped",
  succeeded: "Succeeded",
  failed: "Failed",
  interrupted: "Interrupted",
};
const statusClasses = {
  running: "in_progress", stopping: "in_progress", stopped: "blocked",
  succeeded: "complete", failed: "failed", interrupted: "blocked",
};

export function DevelopmentPipeline({ featureId, initialBatchId = "", canUpload }: {
  featureId: string; initialBatchId?: string; canUpload: boolean;
}) {
  const [pipeline, setPipeline] = useState<Pipeline | null>(null);
  const [batchId, setBatchId] = useState(initialBatchId);
  const [releaseId, setReleaseId] = useState("");
  const [historicalRun, setHistoricalRun] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const queue = useExecutionRequests(featureId, "batch");

  const endpoint = "/features/" + featureId + "/pipeline";
  useEffect(() => {
    let active = true;
    setLoading(true);
    api<Pipeline>(endpoint)
      .then((result) => { if (active) setPipeline(result); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [endpoint, refresh, queue.resultVersion]);

  const batch = pipeline?.batches.find((item) => item.id === batchId) ?? pipeline?.batches[0];
  const release = pipeline?.eligible_releases.find((item) => item.id === releaseId)
    ?? pipeline?.eligible_releases[0];
  const latest = pipeline?.latest_published_run_id;
  const displayedRun = historicalRun ?? latest;

  function reload() {
    queue.refresh();
    setRefresh((value) => value + 1);
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = new FormData(form).get("batch");
    if (!(file instanceof File) || !file.name) return;

    setUploading(true);
    setError("");
    try {
      const uploaded = await api<Batch>(endpoint + "/batches?" + new URLSearchParams({
        filename: file.name,
      }), "POST", file);
      setBatchId(uploaded.id);
      form.reset();
      setRefresh((value) => value + 1);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setUploading(false);
    }
  }

  return (
    <section aria-labelledby="pipeline-heading">
      <div className="section-heading">
        <h2 id="pipeline-heading">Development pipeline</h2>
        <button className="icon-button" aria-label="Refresh pipeline" disabled={loading || uploading}
          onClick={() => { setError(""); reload(); }}>
          <RefreshCw size={15} />
        </button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {queue.error && <p className="error" role="alert">{queue.error}</p>}
      {canUpload && <form className="panel pipeline-upload" onSubmit={(event) => void upload(event)}>
        <label>CSV batch<input name="batch" type="file" accept=".csv,text/csv" required /></label>
        <button className="button primary" disabled={uploading || loading}>
          <Upload size={15} /> {uploading ? "Uploading…" : "Land Batch"}
        </button>
      </form>}
      {loading && <p className="muted" role="status">Loading pipeline…</p>}
      {pipeline && (
        <>
          <div className="pipeline-data">
            <section className="panel" aria-labelledby="raw-heading">
              <h3 id="raw-heading">Raw data</h3>
              {batch ? (
                <>
                  <label className="pipeline-control">
                    Source batch
                    <select value={batch.id} onChange={(event) => setBatchId(event.target.value)}>
                      {pipeline.batches.map((item) => (
                        <option key={item.id} value={item.id}>{item.filename} · {item.sha256.slice(0, 8)}</option>
                      ))}
                    </select>
                  </label>
                  <TablePreview key={batch.id} path={"/pipeline/batches/" + batch.id + "/preview"} label="Raw data" />
                </>
              ) : <p className="muted">Land a CSV batch to inspect the raw data.</p>}
            </section>
            <section className="panel" aria-labelledby="curated-heading">
              <h3 id="curated-heading">Curated data</h3>
              {displayedRun ? (
                <>
                  <p className="muted">Run #{displayedRun}{displayedRun === latest && " · latest publication"}</p>
                  {historicalRun !== null && historicalRun !== latest && (
                    <button className="button secondary" onClick={() => setHistoricalRun(null)}>View Latest</button>
                  )}
                  <TablePreview key={displayedRun} path={"/pipeline/runs/" + displayedRun + "/output"} label="Curated data" />
                </>
              ) : <p className="muted">The first successful run will publish a curated snapshot here.</p>}
            </section>
          </div>

          {batch && canUpload && (
            <section className="panel" aria-labelledby="run-batch-heading">
              <h3 id="run-batch-heading">Run the selected batch</h3>
              {release ? (
                <>
                  <label className="pipeline-control">
                    Verified release
                    <select value={release.id} onChange={(event) => setReleaseId(event.target.value)}>
                      {pipeline.eligible_releases.map((item) => <option key={item.id} value={item.id}>{item.version}</option>)}
                    </select>
                  </label>
                  <button className="button primary" disabled={queue.saving || queue.items.some((item) =>
                    item.release_id === release.id && item.batch_id === batch.id &&
                    (item.state === "queued" || item.state === "running")
                  )} onClick={() => void queue.submit(endpoint + "/requests", {
                    release_id: release.id, batch_id: batch.id,
                  })}>Queue Batch Run</button>
                </>
              ) : <p className="muted">Approve a release and pass its fixture verification to run this batch.</p>}
            </section>
          )}

          <section className="panel" aria-labelledby="batch-requests-heading">
            <h3 id="batch-requests-heading">Manual batch requests</h3>
            {queue.items.length === 0 && <p className="muted">No batch requests yet.</p>}
            <ExecutionRequestList items={queue.items} busy={queue.saving}
              cancel={canUpload ? queue.cancel : undefined} />
          </section>
          <div className="section-heading"><h3>Pipeline runs</h3></div>
          <PipelineRunList featureId={featureId} runs={pipeline.runs} operator={canUpload} refresh={reload} openOutput={(id) => {
            setHistoricalRun(id);
            document.getElementById("curated-heading")?.scrollIntoView({ block: "start" });
          }} />
        </>
      )}
    </section>
  );
}

export function PipelineRunList({ featureId, runs, operator, refresh, openOutput }: {
  featureId: string;
  runs: PipelineRun[];
  operator: boolean;
  refresh: () => void;
  openOutput: (id: number) => void;
}) {
  const stopping = runs.some((run) => run.status === "stopping");
  useEffect(() => {
    if (!stopping) return;
    const timer = window.setTimeout(refresh, 2000);
    return () => window.clearTimeout(timer);
  }, [stopping, refresh]);

  return (
    <>
    {runs.length === 0 && <p className="empty-panel">No pipeline runs yet.</p>}
    {runs.map((run) => (
      <details className="panel release-card" key={run.id}>
        <summary>
          <strong>Run #{run.id} · {run.release_version}</strong>
          <span className={"status status-" + statusClasses[run.status]}>{statusLabels[run.status]}</span>
        </summary>
        <p className="description">{run.detail}</p>
        <dl className="manifest-files">
          {run.deployment_id && <><dt>Deployment</dt><dd>#{run.deployment_id}</dd></>}
          <dt>Source batch</dt><dd className="code">{run.batch_id}</dd>
          <dt>Input SHA-256</dt><dd className="code">{run.input_sha256}</dd>
          <dt>Release ID</dt><dd className="code">{run.release_id}</dd>
          <dt>Manifest SHA-256</dt><dd className="code">{run.manifest_sha256}</dd>
          {run.mapping_version && <><dt>Mapping</dt><dd>{run.mapping_version}</dd></>}
          <dt>Git commit</dt><dd className="code">{run.commit_sha}</dd>
          <dt>Runtime image</dt><dd className="code">{run.image_id}</dd>
          <dt>Verification check</dt><dd className="code">{run.verification_id}</dd>
          <dt>Started</dt><dd>{new Date(run.started_at).toLocaleString()}</dd>
          {run.finished_at && <><dt>Finished</dt><dd>{new Date(run.finished_at).toLocaleString()}</dd></>}
          {run.stop_requested_at && <><dt>Stop requested</dt><dd>{run.stop_requested_by} · {new Date(run.stop_requested_at).toLocaleString()}</dd></>}
          {run.output_sha256 && <><dt>Output SHA-256</dt><dd className="code">{run.output_sha256}</dd></>}
        </dl>
        <div className="mapping-actions">
          {run.status === "succeeded" && (
            <button className="button secondary" onClick={() => openOutput(run.id)}>View Curated Output</button>
          )}
          {operator && run.can_stop && <StopRunButton featureId={featureId} runId={run.id} onChanged={refresh} />}
          <PipelineRunFlow featureId={featureId} runId={run.id} status={run.status} />
        </div>
      </details>
    ))}
    </>
  );
}
