import { Code2, Database, FileInput, GitFork, RefreshCw, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { RowsTable, TablePreview } from "./data-preview";
import { api } from "./model";

const nodes = {
  raw: { label: "Raw Input", icon: FileInput },
  mapping: { label: "Mapped Input", icon: GitFork },
  spark: { label: "PySpark Output", icon: Code2 },
  quality: { label: "Quality Checks", icon: ShieldCheck },
  publication: { label: "Curated Output", icon: Database },
};
type Stage = keyof typeof nodes;
const states = {
  complete: ["Complete", "complete"],
  skipped: ["Skipped", "todo"],
  failed: ["Failed", "failed"],
  blocked: ["Blocked", "blocked"],
  warning: ["Warnings", "warning"],
  pending: ["Pending", "in_progress"],
  not_reached: ["Not reached", "todo"],
  not_recorded: ["Not captured", "todo"],
};
type FlowStage = { stage: Stage; status: keyof typeof states; detail: string; sha256: string | null };
type Flow = {
  stages: FlowStage[];
  quality_rules: { title: string; severity: string; violations: number; detail: string }[];
};

export function PipelineRunFlow({ featureId, runId, status }: {
  featureId: string;
  runId: number;
  status: string;
}) {
  const [open, setOpen] = useState(false);
  const [stage, setStage] = useState<Stage>("raw");
  const [flow, setFlow] = useState<Flow | null>(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const endpoint = "/features/" + featureId + "/pipeline/runs/" + runId + "/flow";
  const flowId = "run-flow-" + runId;
  const selected = flow?.stages.find((item) => item.stage === stage);
  const title = nodes[stage].label;

  useEffect(() => {
    if (!open) return;
    let live = true;
    setFlow(null);
    setError("");
    api<Flow>(endpoint).then((result) => {
      if (live) setFlow(result);
    }).catch((failure: Error) => {
      if (live) setError(failure.message);
    });
    return () => { live = false; };
  }, [open, endpoint, status, refresh]);

  return <>
    <button type="button" className="button secondary" aria-expanded={open} aria-controls={flowId}
      onClick={() => setOpen((value) => !value)}>{open ? "Hide Run Flow" : "Inspect Run Flow"}</button>
    {open && <section className="run-flow mapping-form" id={flowId} aria-labelledby={flowId + "-title"}>
      <div className="item-heading">
        <h4 id={flowId + "-title"}>Run #{runId} flow</h4>
        <button type="button" className="icon-button" aria-label="Refresh run flow" disabled={!flow && !error}
          onClick={() => setRefresh((value) => value + 1)}><RefreshCw size={15} /></button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {!flow && !error && <p className="muted" role="status">Loading run stages…</p>}
      {flow && selected && <>
        <ol className="run-stages" aria-label="Run stages">
          {flow.stages.map((item) => {
            const { label, icon: Icon } = nodes[item.stage];
            const [stateLabel, style] = states[item.status];
            return <li key={item.stage}>
              <button type="button" className="run-stage" aria-pressed={item.stage === stage}
                onClick={() => setStage(item.stage)}>
                <Icon size={17} aria-hidden="true" />
                <span>{label}</span>
                <span className={"status status-" + style}>{stateLabel}</span>
              </button>
            </li>;
          })}
        </ol>
        <div className="mapping-form">
          <h5>{title}</h5>
          <p className="muted">{selected.detail}</p>
          {selected.sha256 && <>
            <dl className="manifest-files">
              <dt>Snapshot SHA-256</dt><dd className="code">{selected.sha256}</dd>
            </dl>
            <TablePreview key={stage + refresh} path={endpoint + "/" + stage + "/preview"} label={title + " rows"} />
          </>}
          {stage === "quality" && flow.quality_rules.length > 0 && (
            <RowsTable label="Run quality results"
              columns={["Rule", "Severity", "Violations", "Result"]}
              rows={flow.quality_rules.map((rule) => [
                rule.title, rule.severity, rule.violations, rule.detail,
              ])} />
          )}
        </div>
      </>}
    </section>}
  </>;
}
