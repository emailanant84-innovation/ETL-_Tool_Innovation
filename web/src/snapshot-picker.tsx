import { useEffect, useState } from "react";
import { api } from "./model";
import type { Kind, SnapshotPage, SnapshotRef } from "./snapshot-queries";

const emptyPage: SnapshotPage = { items: [], next_offset: null };

export function SnapshotPicker({ featureId, value, onChange, disabled }: {
  featureId: string;
  value: SnapshotRef | null;
  onChange: (snapshot: SnapshotRef | null) => void;
  disabled: boolean;
}) {
  const [kind, setKind] = useState<Kind>("landed");
  const [page, setPage] = useState(emptyPage);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const url = "/features/" + featureId + "/query-snapshots?kind=" + kind;

  useEffect(() => {
    let active = true;
    api<SnapshotPage>(url).then((result) => {
      if (active) setPage(result);
    }).catch((failure: Error) => {
      if (active) setError(failure.message);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [url]);

  async function loadOlder() {
    setLoading(true);
    setError("");
    try {
      const next = await api<SnapshotPage>(url + "&offset=" + page.next_offset);
      const items = new Map(page.items.map((item) => [item.snapshot.id, item]));
      next.items.forEach((item) => items.set(item.snapshot.id, item));
      setPage({ items: [...items.values()], next_offset: next.next_offset });
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <div className="form-grid">
        <label>Validation dataset type
          <select value={kind} disabled={disabled || loading} onChange={(event) => {
            onChange(null);
            setPage(emptyPage);
            setLoading(true);
            setError("");
            setKind(event.target.value as Kind);
          }}>
            <option value="landed">Landed batch</option>
            <option value="curated">Curated output</option>
          </select>
        </label>
        <label>Validation snapshot
          <select value={value?.id ?? ""} disabled={disabled || loading} onChange={(event) => {
            onChange(page.items.find((item) => String(item.snapshot.id) === event.target.value)?.snapshot ?? null);
          }}>
            <option value="">Select a snapshot</option>
            {page.items.map((item) => (
              <option key={item.snapshot.id} value={item.snapshot.id}>
                {item.title} · {item.sha256.slice(0, 8)}{item.deployment_id && " · Production #" + item.deployment_id}
              </option>
            ))}
          </select>
        </label>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p className="muted" role="status">Loading validation snapshots…</p>}
      {page.next_offset !== null && <div>
        <button type="button" className="button secondary" disabled={disabled || loading}
          onClick={() => void loadOlder()}>Load Older Snapshots</button>
      </div>}
    </>
  );
}
