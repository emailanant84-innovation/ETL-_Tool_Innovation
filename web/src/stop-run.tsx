import { Square } from "lucide-react";
import { useState } from "react";
import { api } from "./model";

export function StopRunButton({ featureId, runId, onChanged }: {
  featureId: string;
  runId: number;
  onChanged: () => void;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function stop() {
    setPending(true);
    setError("");
    try {
      await api("/features/" + featureId + "/pipeline/runs/" + runId + "/stop", "POST");
    } catch (failure) {
      setError((failure as Error).message);
      setPending(false);
    } finally {
      onChanged();
    }
  }

  return <div>
    <button type="button" className="button secondary" disabled={pending} onClick={() => void stop()}>
      <Square size={14} aria-hidden="true" />{pending ? "Requesting Stop…" : "Stop Run"}
    </button>
    {error && <p className="error" role="alert">{error}</p>}
  </div>;
}
