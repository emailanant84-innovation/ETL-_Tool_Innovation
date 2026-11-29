import { ArrowRight, Plus, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { TablePreview } from "./data-preview";
import { versionLabel, type Version } from "./mapping-select";
import { api } from "./model";

type Pair = { source: string; target: string };
type Reference = Version & { entries: Pair[] };
const operations = { copy: "Copy", trim: "Trim", uppercase: "Uppercase", lowercase: "Lowercase", lookup: "Lookup" };
const policies = { error: "Fail the mapping", keep: "Keep source value", blank: "Use blank" };
type Operation = keyof typeof operations;
type Field = Pair & {
  description: string;
  operation: Operation;
  on_unmapped: keyof typeof policies;
  reference_id: string | null;
};
type Mapping = Version & { fields: Field[]; references: Reference[] };
type Library = { mappings: Mapping[]; references: Reference[] };
type Batch = { id: string; filename: string; columns: string[] };

const emptyField: Field = {
  source: "", target: "", description: "", operation: "copy", on_unmapped: "error", reference_id: null,
};

function IdentityInputs({ name }: { name: string }) {
  return (
    <div className="form-grid">
      <label>Name<input name="name" required maxLength={120} defaultValue={name} autoFocus={!name} /></label>
      <label>Version<input name="version" required maxLength={48} autoFocus={!!name} pattern={"[A-Za-z0-9][A-Za-z0-9._\\-]{0,47}"} /></label>
    </div>
  );
}

function ReferenceEditor({ reference, save, busy, close }: {
  reference: Reference | null;
  save: (payload: object) => void;
  busy: boolean;
  close: () => void;
}) {
  const [entries, setEntries] = useState<Pair[]>(reference?.entries ?? [{ source: "", target: "" }]);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save({ ...Object.fromEntries(new FormData(event.currentTarget)), entries });
  }
  return (
    <form className="panel mapping-form" onSubmit={submit}>
      <h3>New lookup version</h3>
      <IdentityInputs name={reference?.name ?? ""} />
      {entries.map((entry, index) => (
        <div className="lookup-row" key={index}>
          <label>Source value<input maxLength={256} value={entry.source} onChange={(e) => {
            setEntries((items) => items.map((item, i) => i === index ? { ...item, source: e.target.value } : item));
          }} /></label>
          <label>Mapped value<input maxLength={256} value={entry.target} onChange={(e) => {
            setEntries((items) => items.map((item, i) => i === index ? { ...item, target: e.target.value } : item));
          }} /></label>
          <button type="button" className="icon-button" aria-label={"Remove lookup row " + (index + 1)}
            disabled={entries.length === 1} onClick={() => setEntries((items) => items.filter((_, i) => i !== index))}>
            <Trash2 size={14} />
          </button>
        </div>
      ))}
      <div className="mapping-actions">
        <button type="button" className="button secondary" disabled={entries.length >= 1000}
          onClick={() => setEntries((items) => [...items, { source: "", target: "" }])}><Plus size={14} /> Add Entry</button>
        <button type="button" className="button secondary" onClick={close} disabled={busy}>Cancel</button>
        <button className="button primary" disabled={busy}>Save Lookup Version</button>
      </div>
    </form>
  );
}

function MappingEditor({ mapping, references, batch, save, busy, close }: {
  mapping: Mapping | null;
  references: Reference[];
  batch: Batch | null;
  save: (payload: object) => void;
  busy: boolean;
  close: () => void;
}) {
  const [fields, setFields] = useState<Field[]>(mapping?.fields ?? [emptyField]);
  function update(index: number, patch: Partial<Field>) {
    setFields((items) => items.map((item, i) => i === index ? { ...item, ...patch } : item));
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save({ ...Object.fromEntries(new FormData(event.currentTarget)), fields });
  }
  return (
    <form className="panel mapping-form" onSubmit={submit}>
      <h3>New mapping version</h3>
      <IdentityInputs name={mapping?.name ?? ""} />
      <datalist id="mapping-input-columns">
        {batch?.columns.map((column) => <option key={column} value={column} />)}
      </datalist>
      {fields.map((field, index) => (
        <fieldset className="mapping-field" key={index}>
          <legend>Target field {index + 1}</legend>
          <div className="form-grid">
            <label>Source field<input list="mapping-input-columns" required maxLength={160} value={field.source}
              onChange={(e) => update(index, { source: e.target.value })} /></label>
            <label>Target name<input required maxLength={160} value={field.target}
              onChange={(e) => update(index, { target: e.target.value })} /></label>
          </div>
          <label>Definition<input maxLength={500} value={field.description}
            onChange={(e) => update(index, { description: e.target.value })} /></label>
          <div className="mapping-actions">
            <label>Operation<select value={field.operation} onChange={(e) => update(index, {
              operation: e.target.value as Operation, reference_id: null, on_unmapped: "error",
            })}>
              {Object.entries(operations).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <button type="button" className="icon-button" aria-label={"Remove target field " + (index + 1)}
              disabled={fields.length === 1} onClick={() => setFields((items) => items.filter((_, i) => i !== index))}>
              <Trash2 size={14} />
            </button>
          </div>
          {field.operation === "lookup" && (
            <div className="form-grid">
              <label>Reference version<select required value={field.reference_id ?? ""}
                onChange={(e) => update(index, { reference_id: e.target.value || null })}>
                <option value="">Select a lookup version</option>
                {references.map((item) => <option key={item.id} value={item.id}>{versionLabel(item)}</option>)}
              </select></label>
              <label>Unmatched values<select value={field.on_unmapped}
                onChange={(e) => update(index, { on_unmapped: e.target.value as Field["on_unmapped"] })}>
                {Object.entries(policies).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select></label>
            </div>
          )}
        </fieldset>
      ))}
      <div className="mapping-actions">
        <button type="button" className="button secondary" disabled={fields.length >= 50}
          onClick={() => setFields((items) => [...items, emptyField])}><Plus size={14} /> Add Field</button>
        <button type="button" className="button secondary" onClick={close} disabled={busy}>Cancel</button>
        <button className="button primary" disabled={busy}>Save Mapping Version</button>
      </div>
    </form>
  );
}

type Editor = { type: "mapping"; from: Mapping | null } | { type: "reference"; from: Reference | null };

export function MappingWorkbench({ featureId, editable }: { featureId: string; editable: boolean }) {
  const [library, setLibrary] = useState<Library>({ mappings: [], references: [] });
  const [batches, setBatches] = useState<Batch[]>([]);
  const [mappingId, setMappingId] = useState("");
  const [batchId, setBatchId] = useState("");
  const [node, setNode] = useState<"raw" | "mapped">("raw");
  const [editor, setEditor] = useState<Editor | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const endpoint = "/features/" + featureId;
  useEffect(() => {
    let active = true;
    Promise.all([api<Library>(endpoint + "/mappings"), api<{ batches: Batch[] }>(endpoint + "/pipeline")])
      .then(([result, pipeline]) => {
        if (!active) return;
        setLibrary(result);
        setBatches(pipeline.batches);
      })
      .catch((failure: Error) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, [endpoint]);

  async function save(payload: object) {
    setBusy(true);
    setError("");
    try {
      if (editor?.type === "reference") {
        const reference = await api<Reference>(endpoint + "/references", "POST", payload);
        setLibrary((previous) => ({ ...previous, references: [reference, ...previous.references] }));
      } else {
        const mapping = await api<Mapping>(endpoint + "/mappings", "POST", payload);
        setLibrary((previous) => ({ ...previous, mappings: [mapping, ...previous.mappings] }));
        setMappingId(mapping.id);
        setNode("mapped");
      }
      setEditor(null);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const batch = batches.find((item) => item.id === batchId) ?? batches[0] ?? null;
  const mapping = library.mappings.find((item) => item.id === mappingId) ?? library.mappings[0];
  const preview = batch && (node === "raw" || !mapping
    ? "/pipeline/batches/" + batch.id + "/preview"
    : "/mappings/" + mapping.id + "/preview?batch_id=" + batch.id);
  const previewLabel = node === "mapped" && mapping ? "Mapped output" : "Raw input";

  return (
    <section aria-labelledby="mapping-heading">
      <div className="section-heading">
        <h2 id="mapping-heading">Field mappings</h2>
        {editable && <button className="button primary" disabled={!!editor}
          onClick={() => { setError(""); setEditor({ type: "mapping", from: null }); }}>
          <Plus size={15} /> New Mapping
        </button>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {editor?.type === "mapping" && <MappingEditor mapping={editor.from} references={library.references}
        batch={batch} busy={busy} save={(payload) => void save(payload)} close={() => { setError(""); setEditor(null); }} />}
      <section className="panel mapping-form" aria-label="Mapping preview">
        <div className="form-grid">
          <label>Source batch<select value={batch?.id ?? ""} onChange={(e) => setBatchId(e.target.value)} disabled={!batch}>
            {!batch && <option value="">Land a CSV in Pipeline</option>}
            {batches.map((item) => <option key={item.id} value={item.id}>{item.filename}</option>)}
          </select></label>
          <label>Saved mapping<select value={mapping?.id ?? ""} onChange={(e) => setMappingId(e.target.value)} disabled={!mapping}>
            {!mapping && <option value="">No saved mappings</option>}
            {library.mappings.map((item) => <option key={item.id} value={item.id}>{versionLabel(item)}</option>)}
          </select></label>
        </div>
        {mapping && (
          <details>
            <summary>Review saved fields</summary>
            <dl className="manifest-files">
              {mapping.fields.map((field) => (
                <div className="field-definition" key={field.target}>
                  <dt>{field.target}</dt>
                  <dd>{field.source} · {operations[field.operation]}
                    {field.reference_id && " · " + mapping.references.filter((item) => item.id === field.reference_id).map(versionLabel).join("")}
                    {field.description && <p className="muted">{field.description}</p>}
                  </dd>
                </div>
              ))}
            </dl>
            {editable && <button className="button secondary" disabled={!!editor}
              onClick={() => setEditor({ type: "mapping", from: mapping })}>Create Mapping Version</button>}
          </details>
        )}
        {batch && (
          <>
            <div className="mapping-actions" aria-label="Preview nodes">
              <button className="button secondary" aria-pressed={previewLabel === "Raw input"}
                onClick={() => setNode("raw")}>Raw Input</button>
              <ArrowRight size={16} />
              <button className="button secondary" aria-pressed={previewLabel === "Mapped output"}
                disabled={!mapping} onClick={() => setNode("mapped")}>Mapped Output</button>
            </div>
            {preview && <TablePreview key={preview} path={preview} label={previewLabel} />}
          </>
        )}
      </section>

      <div className="section-heading">
        <h3>Reference lookups</h3>
        {editable && <button className="button secondary" disabled={!!editor}
          onClick={() => { setError(""); setEditor({ type: "reference", from: null }); }}>
          <Plus size={15} /> New Lookup
        </button>}
      </div>
      {editor?.type === "reference" && <ReferenceEditor reference={editor.from} busy={busy}
        save={(payload) => void save(payload)} close={() => { setError(""); setEditor(null); }} />}
      {!library.references.length && <p className="empty-panel">No reference lookups yet.</p>}
      {library.references.map((reference) => (
        <details className="panel release-card" key={reference.id}>
          <summary><strong>{versionLabel(reference)}</strong><span className="muted">{reference.entries.length} entries</span></summary>
          <div className="preview-table reference-entries">
            <table aria-label={versionLabel(reference)}>
              <thead><tr><th scope="col">Source value</th><th scope="col">Mapped value</th></tr></thead>
              <tbody>{reference.entries.map((entry) => (
                <tr key={entry.source}><td>{entry.source}</td><td>{entry.target}</td></tr>
              ))}</tbody>
            </table>
          </div>
          {editable && <button className="button secondary" disabled={!!editor}
            onClick={() => setEditor({ type: "reference", from: reference })}>Create Lookup Version</button>}
        </details>
      ))}
    </section>
  );
}
