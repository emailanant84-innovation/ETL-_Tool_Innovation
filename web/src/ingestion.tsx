import { Plus, RefreshCw, Upload } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { TablePreview } from "./data-preview";
import { api } from "./model";

type Source = { id: string; name: string; checkpoint: number };
type Schema = { id: string; version: number; columns: string[]; schema_sha256: string };
type Receipt = {
  id: string;
  sequence: number;
  filename: string;
  sha256: string;
  columns: string[];
  row_count: number;
  state: "accepted" | "held" | "rejected";
  drift: { added: string[]; removed: string[]; reordered: boolean } | null;
  review_note: string;
  schema_id: string | null;
  raw_batch_id: string | null;
};

type SourceDetails = { source: Source; schemas: Schema[]; receipts: Receipt[] };
const stateLabels = { accepted: "Accepted", held: "Awaiting Review", rejected: "Rejected" };
const stateClasses = { accepted: "complete", held: "blocked", rejected: "failed" };
const maxSequence = 2147483647;

function ReceiptCard({ receipt, schema, busy, openBatch, review }: {
  receipt: Receipt;
  schema?: Schema;
  busy: boolean;
  openBatch: (id: string) => void;
  review: (id: string, approve: boolean, note: string) => void;
}) {
  const [preview, setPreview] = useState(false);
  function decide(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
    if (!button) return;
    const note = new FormData(event.currentTarget).get("note");
    review(receipt.id, button.value === "approve", String(note ?? ""));
  }
  return (
    <details className="panel release-card quality-result">
      <summary>
        <strong>Sequence {receipt.sequence} · {receipt.filename}</strong>
        <span className={"status status-" + stateClasses[receipt.state]}>{stateLabels[receipt.state]}</span>
      </summary>
      <dl className="manifest-files">
        <dt>Rows</dt><dd>{receipt.row_count}</dd>
        <dt>Header</dt><dd>{receipt.columns.join(", ")}</dd>
        <dt>Payload SHA-256</dt><dd className="code">{receipt.sha256}</dd>
        {schema && <><dt>Accepted schema</dt><dd>Version {schema.version}</dd></>}
        {receipt.review_note && <><dt>Review note</dt><dd>{receipt.review_note}</dd></>}
        {receipt.drift?.added.length ? <><dt>Added fields</dt><dd>{receipt.drift.added.join(", ")}</dd></> : null}
        {receipt.drift?.removed.length ? <><dt>Removed fields</dt><dd>{receipt.drift.removed.join(", ")}</dd></> : null}
        {receipt.drift?.reordered && <><dt>Field order</dt><dd>Existing fields were reordered.</dd></>}
      </dl>
      <div className="mapping-actions">
        <button className="button secondary" aria-expanded={preview}
          onClick={() => setPreview((value) => !value)}>Preview CSV</button>
        {receipt.raw_batch_id && <button className="button secondary"
          onClick={() => openBatch(receipt.raw_batch_id!)}>Open in Pipeline</button>}
      </div>
      {preview && <TablePreview path={"/ingestion/receipts/" + receipt.id + "/preview"} label="Submitted CSV" />}
      {receipt.state === "held" && (
        <form className="mapping-form finding-form" onSubmit={decide}>
          <label>Schema review note<textarea name="note" rows={3} required maxLength={5000} /></label>
          <div className="mapping-actions">
            <button className="button primary" value="approve" disabled={busy}>Approve Header and Land</button>
            <button className="button secondary" value="reject" disabled={busy}>Reject Submission</button>
          </div>
        </form>
      )}
    </details>
  );
}

export function IngestionWorkbench({ featureId, openBatch }: { featureId: string; openBatch: (id: string) => void }) {
  const [sources, setSources] = useState<Source[]>([]);
  const [sourceId, setSourceId] = useState("");
  const [detail, setDetail] = useState<SourceDetails | null>(null);
  const [adding, setAdding] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [loadingList, setLoadingList] = useState(true);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const base = "/features/" + featureId + "/ingestion/sources";
  const selectedId = sourceId || sources[0]?.id;

  useEffect(() => {
    let active = true;
    api<Source[]>(base)
      .then((items) => { if (active) setSources(items); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoadingList(false); });
    return () => { active = false; };
  }, [base]);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    setLoading(true);
    api<SourceDetails>("/ingestion/sources/" + selectedId)
      .then((item) => { if (active) setDetail(item); })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [selectedId, refresh]);

  async function action(operation: () => Promise<void>) {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      await operation();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function createSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void action(async () => {
      const source = await api<Source>(base, "POST", {
        name: data.get("name"), initial_checkpoint: Number(data.get("checkpoint") ?? 0),
      });
      setSources((items) => [...items, source]);
      setSourceId(source.id);
      setAdding(false);
    });
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const file = data.get("csv");
    if (!selectedId || !(file instanceof File) || !file.name) return;
    void action(async () => {
      const query = new URLSearchParams({ sequence: String(data.get("sequence")), filename: file.name });
      const receipt = await api<Receipt>("/ingestion/sources/" + selectedId + "/batches?" + query, "POST", file);
      setNotice("Sequence " + receipt.sequence + " · " + stateLabels[receipt.state]);
      form.reset();
      setRefresh((value) => value + 1);
    });
  }

  function review(id: string, approve: boolean, note: string) {
    void action(async () => {
      const receipt = await api<Receipt>("/ingestion/receipts/" + id + "/review", "POST", { approve, note });
      setNotice("Sequence " + receipt.sequence + " · " + stateLabels[receipt.state]);
      setRefresh((value) => value + 1);
    });
  }

  const current = detail?.source.id === selectedId ? detail : null;

  return (
    <section aria-labelledby="ingestion-heading">
      <div className="section-heading">
        <h2 id="ingestion-heading">Ingestion sources</h2>
        <div className="mapping-actions">
          {selectedId && <button className="icon-button" aria-label="Refresh source" disabled={loading || busy}
            onClick={() => { setError(""); setRefresh((value) => value + 1); }}><RefreshCw size={15} /></button>}
          <button className="button primary" disabled={adding || loadingList || busy}
            onClick={() => { setError(""); setAdding(true); }}><Plus size={15} /> New Source</button>
        </div>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {notice && <p className="muted ingestion-notice" role="status">{notice}</p>}
      {loadingList && <p className="muted" role="status">Loading sources…</p>}
      {adding && (
        <form className="panel mapping-form" onSubmit={createSource}>
          <div className="form-grid">
            <label>Source name<input name="name" required maxLength={120} autoFocus /></label>
            <label>Starting checkpoint<input name="checkpoint" type="number" min={0} max={maxSequence - 1} required defaultValue={0} /></label>
          </div>
          <div className="mapping-actions">
            <button type="button" className="button secondary" disabled={busy} onClick={() => setAdding(false)}>Cancel</button>
            <button className="button primary" disabled={busy}>Save Source</button>
          </div>
        </form>
      )}
      {!loadingList && !sources.length && !adding && <p className="empty-panel">Create a source to track ordered CSV deliveries.</p>}
      {sources.length > 0 && (
        <div className="panel mapping-form">
          <label>Source<select value={selectedId ?? ""} disabled={busy} onChange={(event) => {
            setSourceId(event.target.value); setError(""); setNotice("");
          }}>
            {sources.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select></label>
          {current && (
            <dl className="manifest-files">
              <dt>Checkpoint</dt><dd>{current.source.checkpoint}</dd>
              <dt>Active schema</dt><dd>{current.schemas.length ? "Version " + current.schemas[0].version : "Awaiting first delivery"}</dd>
              <dt>Source ID</dt><dd className="code">{current.source.id}</dd>
            </dl>
          )}
        </div>
      )}
      {loading && <p className="muted" role="status">Loading delivery history…</p>}
      {current && (
        <>
          <form className="panel mapping-form" onSubmit={upload} key={current.source.id + ":" + current.source.checkpoint}>
            <div className="form-grid">
              <label>Sequence<input type="number" min={1} max={maxSequence} name="sequence" required
                defaultValue={Math.min(current.source.checkpoint + 1, maxSequence)} /></label>
              <label>CSV file<input type="file" name="csv" accept=".csv,text/csv" required /></label>
            </div>
            <div><button className="button primary" disabled={busy || loading}><Upload size={15} /> Submit CSV</button></div>
          </form>
          {current.schemas.length > 0 && (
            <details className="panel release-card quality-result">
              <summary><strong>Schema history</strong></summary>
              <dl className="manifest-files">
                {current.schemas.map((schema) => (
                  <div className="field-definition" key={schema.id}>
                    <dt>Version {schema.version}</dt>
                    <dd>{schema.columns.join(", ")}<p className="muted code git-digest">{schema.schema_sha256}</p></dd>
                  </div>
                ))}
              </dl>
            </details>
          )}
          <div className="section-heading"><h3>Delivery history</h3></div>
          {!current.receipts.length && <p className="empty-panel">Submitted files will appear here.</p>}
          {current.receipts.map((receipt) => (
            <ReceiptCard key={receipt.id} receipt={receipt} busy={busy || loading} openBatch={openBatch}
              schema={current.schemas.find((item) => item.id === receipt.schema_id)} review={review} />
          ))}
        </>
      )}
    </section>
  );
}
