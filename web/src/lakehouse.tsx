import { ArrowRight, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { TablePreview } from "./data-preview";
import { api } from "./model";

type Dataset = {
  id: string;
  kind: "raw" | "curated";
  table_name: string;
  snapshot_id: string;
  data_sha256: string;
  row_count: number;
  columns: string[];
  created_at: string;
  raw_batch_id: string;
  filename: string;
  input_dataset_id: string | null;
  pipeline_run_id: number | null;
  deployment_id: number | null;
  release_version: string | null;
  git_commit: string | null;
  manifest_sha256: string | null;
  mapping_version: string | null;
};

type CatalogView = {
  configured: boolean;
  pending_raw: number;
  pending_curated: number;
  latest_published_run_id: number | null;
  datasets: Dataset[];
};

function datasetName(dataset: Dataset) {
  return dataset.kind === "raw"
    ? "Raw · " + dataset.filename + " · " + dataset.data_sha256.slice(0, 8)
    : (dataset.deployment_id ? "Production" : "Curated") + " · Run #" + dataset.pipeline_run_id;
}

export function LakehouseWorkbench({ featureId, initialDatasetId = "" }: {
  featureId: string; initialDatasetId?: string;
}) {
  const [catalog, setCatalog] = useState<CatalogView | null>(null);
  const [datasetId, setDatasetId] = useState(initialDatasetId);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    api<CatalogView>("/features/" + featureId + "/lakehouse")
      .then((result) => { if (active) setCatalog(result); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [featureId, refresh]);

  const dataset = catalog?.datasets.find((item) => item.id === datasetId)
    ?? catalog?.datasets.find((item) => item.kind === "curated" && item.pipeline_run_id === catalog.latest_published_run_id)
    ?? catalog?.datasets[0];
  const source = catalog?.datasets.find((item) => item.id === dataset?.input_dataset_id);

  return (
    <section aria-labelledby="lakehouse-heading">
      <div className="section-heading">
        <h2 id="lakehouse-heading">Iceberg datasets</h2>
        <button className="icon-button" aria-label="Refresh lakehouse" disabled={loading}
          onClick={() => { setError(""); setRefresh((value) => value + 1); }}><RefreshCw size={15} /></button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p className="muted" role="status">Loading datasets…</p>}
      {catalog && (
        <>
          {(!catalog.configured || catalog.pending_raw + catalog.pending_curated > 0) && (
            <div className="panel mapping-form">
              {!catalog.configured && <p>Set ETL_LAKEHOUSE_DIR for the API and sync worker.</p>}
              <p className="muted">{catalog.pending_raw} raw batches · {catalog.pending_curated} successful runs awaiting sync</p>
              <pre className="code">{"uv run --group lakehouse --locked python -m etl_workbench.lakehouse " + featureId}</pre>
            </div>
          )}
          {dataset ? (
            <section className="panel mapping-form" aria-label="Dataset snapshot">
              <label>Dataset snapshot
                <select value={dataset.id} onChange={(event) => setDatasetId(event.target.value)}>
                  {catalog.datasets.map((item) => <option key={item.id} value={item.id}>{datasetName(item)}</option>)}
                </select>
              </label>
              {source && (
                <div className="mapping-actions lakehouse-lineage" aria-label="Dataset lineage">
                  <button className="button secondary" onClick={() => setDatasetId(source.id)}>{datasetName(source)}</button>
                  <ArrowRight size={15} />
                  <span>Run #{dataset.pipeline_run_id}</span>
                  <ArrowRight size={15} />
                  <span>Curated snapshot</span>
                </div>
              )}
              <dl className="manifest-files">
                <dt>Iceberg table</dt><dd className="code">{dataset.table_name}</dd>
                <dt>Snapshot ID</dt><dd className="code">{dataset.snapshot_id}</dd>
                <dt>Rows</dt><dd>{dataset.row_count}</dd>
                <dt>Columns</dt><dd>{dataset.columns.join(", ") || "—"}</dd>
                <dt>Synced</dt><dd>{new Date(dataset.created_at).toLocaleString()}</dd>
                {dataset.release_version && <><dt>Release</dt><dd>{dataset.release_version}</dd></>}
                {dataset.deployment_id && <><dt>Production deployment</dt><dd>#{dataset.deployment_id}</dd></>}
                {dataset.mapping_version && <><dt>Mapping</dt><dd>{dataset.mapping_version}</dd></>}
              </dl>
              <details>
                <summary>Data fingerprints</summary>
                <dl className="manifest-files">
                  <dt>Data SHA-256</dt><dd className="code">{dataset.data_sha256}</dd>
                  <dt>Raw batch ID</dt><dd className="code">{dataset.raw_batch_id}</dd>
                  {dataset.git_commit && <><dt>Git commit</dt><dd className="code">{dataset.git_commit}</dd></>}
                  {dataset.manifest_sha256 && <><dt>Release manifest SHA-256</dt><dd className="code">{dataset.manifest_sha256}</dd></>}
                </dl>
              </details>
              {catalog.configured && (
                <TablePreview key={dataset.id} path={"/lakehouse/datasets/" + dataset.id + "/preview"}
                  label={dataset.kind === "raw" ? "Raw Iceberg data" : "Curated Iceberg data"} />
              )}
            </section>
          ) : <p className="empty-panel">Synced batches and successful run outputs will appear here.</p>}
        </>
      )}
    </section>
  );
}
