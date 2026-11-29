import { useEffect, useState } from "react";
import { api } from "./model";

export type RequestState = "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
type ExecutionRequest = {
  id: string;
  release_id: string;
  batch_id: string | null;
  deployment_id: number | null;
  version: string;
  filename: string | null;
  requested_by: string;
  state: RequestState;
  detail: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  release_check_id: string | null;
  pipeline_run_id: number | null;
  stopping: boolean;
};

export const executionStatuses = {
  queued: ["Queued", "todo"],
  running: ["Running", "in_progress"],
  succeeded: ["Succeeded", "complete"],
  failed: ["Failed", "failed"],
  cancelled: ["Cancelled", "todo"],
  interrupted: ["Interrupted", "blocked"],
};

export function useExecutionRequests(featureId: string, kind: "verification" | "batch" | "production") {
  const [items, setItems] = useState<ExecutionRequest[]>([]);
  const [revision, setRevision] = useState(0);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    let active = true;
    let timer: number;
    async function poll() {
      try {
        const requests = await api<ExecutionRequest[]>(
          "/features/" + featureId + "/execution-requests?kind=" + kind,
        );
        if (active) {
          setItems(requests);
          setLoadError("");
        }
      } catch (failure) {
        if (active) setLoadError((failure as Error).message);
      } finally {
        if (active) timer = window.setTimeout(() => void poll(), 4000);
      }
    }
    void poll();
    return () => { active = false; window.clearTimeout(timer); };
  }, [featureId, kind, revision]);

  function refresh() {
    setRevision((value) => value + 1);
  }

  async function submit(path: string, payload?: object) {
    setSaving(true);
    setActionError("");
    try {
      await api<ExecutionRequest>(path, "POST", payload);
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      refresh();
      setSaving(false);
    }
  }

  const resultVersion = items
    .filter((item) => item.release_check_id || item.pipeline_run_id)
    .map((item) => item.id + item.state + item.stopping).join("|");
  return {
    items, saving, resultVersion, error: actionError || loadError, refresh, submit,
    cancel: (id: string) => submit("/execution-requests/" + id + "/cancel"),
  };
}

export function ExecutionRequestList({ items, busy, cancel }: {
  items: ExecutionRequest[];
  busy: boolean;
  cancel?: (id: string) => Promise<void>;
}) {
  return (
    <div className="execution-requests">
      {items.map((item) => {
        const [label, style] = item.stopping ? ["Stopping", "in_progress"]
          : item.state === "cancelled" && item.pipeline_run_id !== null ? ["Stopped", "blocked"]
          : executionStatuses[item.state];
        return (
          <article key={item.id} className="subtask execution-request">
            <div className="item-heading">
              <div>
                {item.filename && <h4>{item.filename} · {item.version}</h4>}
                <p>{item.detail}</p>
                <p className="muted">{item.requested_by} · {new Date(item.created_at).toLocaleString()}
                  {item.deployment_id !== null && " · Deployment #" + item.deployment_id}
                  {item.pipeline_run_id !== null && " · Run #" + item.pipeline_run_id}
                </p>
                {item.started_at && <p className="muted">Started {new Date(item.started_at).toLocaleString()}</p>}
                {item.finished_at && <p className="muted">Finished {new Date(item.finished_at).toLocaleString()}</p>}
              </div>
              <span role="status" className={"status status-" + style}>{label}</span>
            </div>
            {item.state === "queued" && cancel && (
              <button className="button secondary" disabled={busy}
                onClick={() => void cancel(item.id)}>Cancel Request</button>
            )}
          </article>
        );
      })}
    </div>
  );
}
