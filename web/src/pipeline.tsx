import { RefreshCw, Upload } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "./model";

type Batch = { id: string; filename: string; sha256: string; row_count: number };
type PipelineRun = {
  id: number;
  batch_id: string;
  release_id: string;
  release_version: string;
  verification_id: string;
  input_sha256: string;
  manifest_sha256: string;
  commit_sha: string;
  image_id: string;
  started_at: string;
  finished_at: string | null;
  status: "running" | "succeeded" | "failed" | "interrupted";
  detail: string;
  output_rows: number | null;
  output_sha256: string | null;
};
type Pipeline = {
  batches: Batch[];
  runs: PipelineRun[];
  latest_published_run_id: number | null;
  eligible_releases: { id: string; version: string }[];
};
type Preview = { columns: string[]; rows: unknown[][]; total_columns: number; total_rows: number };

const statusLabels = {
  running: "Running",
  succeeded: "Succeeded",
  failed: "Failed",
  interrupted: "Interrupted",
};
const statusClasses = { running: "in_progress", succeeded: "complete", failed: "failed", interrupted: "blocked" };

function displayCell(cell: unknown): string {
  if (cell === null) return "NULL";
  return typeof cell === "object" ? JSON.stringify(cell) : String(cell);
}

function TablePreview({ path, label }: { path: string; label: string }) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    api<Preview>(path)
      .then((result) => { if (active) setPreview(result); })
      .catch((failure: Error) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, [path]);

  if (error) return <p className="error" role="alert">{error}</p>;
  if (!preview) return <p className="muted" role="status">Loading rows…</p>;
  if (!preview.total_rows) return <p className="muted">This snapshot has zero rows.</p>;

  return (
    <>
      <p className="muted preview-count">
        {preview.rows.length} of {preview.total_rows} rows · {preview.columns.length} of {preview.total_columns} columns
      </p>
      <div className="preview-table" tabIndex={0} aria-label={label + " table"}>
        <table aria-label={label}>
          <thead><tr>{preview.columns.map((column) => <th key={column} scope="col">{column}</th>)}</tr></thead>
          <tbody>
            {preview.rows.map((row, index) => (
              <tr key={index}>{row.map((cell, position) => (
                <td key={preview.columns[position]}>{displayCell(cell)}</td>
              ))}</tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function DevelopmentPipeline({ featureId }: { featureId: string }) {
  const [pipeline, setPipeline] = useState<Pipeline | null>(null);
  const [batchId, setBatchId] = useState("");
  const [releaseId, setReleaseId] = useState("");
  const [historicalRun, setHistoricalRun] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");

  const endpoint = "/features/" + featureId + "/pipeline";
  useEffect(() => {
    let active = true;
    setLoading(true);
    api<Pipeline>(endpoint)
      .then((result) => { if (active) setPipeline(result); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [endpoint, refresh]);

  const batch = pipeline?.batches.find((item) => item.id === batchId) ?? pipeline?.batches[0];
  const release = pipeline?.eligible_releases.find((item) => item.id === releaseId)
    ?? pipeline?.eligible_releases[0];
  const latest = pipeline?.latest_published_run_id;
  const displayedRun = historicalRun ?? latest;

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
          onClick={() => { setError(""); setRefresh((value) => value + 1); }}>
          <RefreshCw size={15} />
        </button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      <form className="panel pipeline-upload" onSubmit={(event) => void upload(event)}>
        <label>CSV batch<input name="batch" type="file" accept=".csv,text/csv" required /></label>
        <button className="button primary" disabled={uploading || loading}>
          <Upload size={15} /> {uploading ? "Uploading…" : "Land Batch"}
        </button>
      </form>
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

          {batch && (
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
                  <p className="muted">Run this command from the local workbench checkout.</p>
                  <pre className="code">{"uv run --locked python -m etl_workbench.pipeline " + release.id + " " + batch.id}</pre>
                </>
              ) : <p className="muted">Approve a release and pass its fixture verification to run this batch.</p>}
            </section>
          )}

          <div className="section-heading"><h3>Pipeline runs</h3></div>
          {pipeline.runs.length === 0 && <p className="empty-panel">No pipeline runs yet.</p>}
          {pipeline.runs.map((run) => (
            <details className="panel release-card" key={run.id}>
              <summary>
                <strong>Run #{run.id} · {run.release_version}</strong>
                <span className={"status status-" + statusClasses[run.status]}>{statusLabels[run.status]}</span>
              </summary>
              <p className="description">{run.detail}</p>
              <dl className="manifest-files">
                <dt>Source batch</dt><dd className="code">{run.batch_id}</dd>
                <dt>Input SHA-256</dt><dd className="code">{run.input_sha256}</dd>
                <dt>Release ID</dt><dd className="code">{run.release_id}</dd>
                <dt>Manifest SHA-256</dt><dd className="code">{run.manifest_sha256}</dd>
                <dt>Git commit</dt><dd className="code">{run.commit_sha}</dd>
                <dt>Runtime image</dt><dd className="code">{run.image_id}</dd>
                <dt>Verification check</dt><dd className="code">{run.verification_id}</dd>
                <dt>Started</dt><dd>{new Date(run.started_at).toLocaleString()}</dd>
                {run.finished_at && <><dt>Finished</dt><dd>{new Date(run.finished_at).toLocaleString()}</dd></>}
                {run.output_sha256 && <><dt>Output SHA-256</dt><dd className="code">{run.output_sha256}</dd></>}
              </dl>
              {run.status === "succeeded" && (
                <button className="button secondary" onClick={() => {
                  setHistoricalRun(run.id);
                  document.getElementById("curated-heading")?.scrollIntoView({ block: "start" });
                }}>View Curated Output</button>
              )}
            </details>
          ))}
        </>
      )}
    </section>
  );
}
