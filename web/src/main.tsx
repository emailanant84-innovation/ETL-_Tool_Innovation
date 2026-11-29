import "@fontsource-variable/inter";
import {
  ArrowUpRight,
  CalendarClock,
  FileInput,
  ShieldCheck,
  Database,
  ClipboardCheck,
  Code2,
  GitPullRequest,
  History,
  LayoutList,
  ListFilter,
  Link2,
  PackageCheck,
  ListTree,
  Plus,
  Rocket,
  Workflow,
} from "lucide-react";
import { lazy, Suspense, useEffect, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { SessionGate, type OperatorSession } from "./auth";
import { CodeLinkPreview } from "./code-link";
import { FinalReview } from "./final-review";
import { WorkForm, type FormSpec } from "./forms";
import { IngestionWorkbench } from "./ingestion";
import { LakehouseWorkbench } from "./lakehouse";
import { MappingWorkbench } from "./mappings";
import { QualityWorkbench } from "./quality";
import { DevelopmentPipeline } from "./pipeline";
import { ProductionPipeline } from "./production";
import { ScheduleWorkbench } from "./schedule";
import { ScriptExecutionHistory, ScriptProgramControls } from "./script-execution";
import { SnapshotQueries } from "./snapshot-queries";
import { SqlValidation } from "./sql-validation";
import { ReleasePanel } from "./releases";
import {
  api,
  outcomes,
  requirementsOf,
  stages,
  subtaskKinds,
  taskStates,
  workStates,
  type Feature,
  type Run,
  type TaskState,
  type ValidationTask,
  type WorkItem,
} from "./model";
import "./styles.css";

const CodeDrafts = lazy(() => import("./code-drafts"));

const tabs = [
  { id: "delivery", label: "Delivery", icon: ListTree },
  { id: "validation", label: "Validation Epic", icon: ClipboardCheck },
  { id: "runs", label: "Run History", icon: History },
  { id: "code", label: "Code", icon: Code2 },
  { id: "releases", label: "Releases", icon: PackageCheck },
  { id: "ingestion", label: "Ingestion", icon: FileInput },
  { id: "pipeline", label: "Pipeline", icon: Workflow },
  { id: "production", label: "Production", icon: Rocket },
  { id: "schedule", label: "Schedule", icon: CalendarClock },
  { id: "lakehouse", label: "Lakehouse", icon: Database },
  { id: "quality", label: "Data Quality", icon: ShieldCheck },
  { id: "queries", label: "Queries", icon: Database },
  { id: "mappings", label: "Mappings", icon: ListFilter },
] as const;
type Tab = (typeof tabs)[number]["id"];

function StatusSelect<T extends string>({
  states,
  value,
  label,
  update,
  disabled,
}: {
  states: Record<T, string>;
  value: T;
  label: string;
  update: (status: T) => void;
  disabled?: boolean;
}) {
  return (
    <select
      className={"status status-" + value}
      aria-label={label}
      disabled={disabled}
      value={value}
      onChange={(event) => update(event.target.value as T)}
    >
      {(Object.keys(states) as T[]).map((state) => (
        <option key={state} value={state}>{states[state]}</option>
      ))}
    </select>
  );
}

function Plan({
  plan,
  saving,
  save,
  editable,
}: {
  plan: ValidationTask;
  saving: boolean;
  save: (status: TaskState, note: string) => void;
  editable: boolean;
}) {
  const [status, setStatus] = useState(plan.status);
  const [note, setNote] = useState(plan.completion_note);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save(status, note);
  }

  return (
    <form className="plan-form" onSubmit={submit}>
      <div className="plan-controls">
        <StatusSelect states={taskStates} value={status} label="Script Plan status" update={setStatus} disabled={!editable} />
        {editable && <button className="button secondary" disabled={saving || (status === plan.status && note === plan.completion_note)}>
          Save plan
        </button>}
      </div>
      <label>
        Completion notes
        <textarea value={note} readOnly={!editable} onChange={(event) => setNote(event.target.value)} rows={3} maxLength={500} />
      </label>
    </form>
  );
}

function App({ session, signOut }: { session: OperatorSession; signOut: () => Promise<void> }) {
  const [features, setFeatures] = useState<WorkItem[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [feature, setFeature] = useState<Feature | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [tab, setTab] = useState<Tab>("delivery");
  const [form, setForm] = useState<FormSpec | null>(null);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const [highlight, setHighlight] = useState("");
  const [lakehouseDataset, setLakehouseDataset] = useState("");
  const [pipelineBatch, setPipelineBatch] = useState("");
  const [releaseRevision, setReleaseRevision] = useState(0);
  const [reviewRevision, setReviewRevision] = useState(0);
  const [draftDirty, setDraftDirty] = useState(false);

  useEffect(() => {
    if (!draftDirty) return;
    function guard(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [draftDirty]);

  useEffect(() => {
    let active = true;
    async function loadFeatures() {
      try {
        const items = await api<WorkItem[]>("/features");
        if (!active) return;
        setFeatures(items);
        setActiveId(items[0]?.id ?? null);
        setReady(true);
      } catch (failure) {
        if (active) setError((failure as Error).message);
      } finally {
        if (active) setLoading(false);
      }
    }
    void loadFeatures();
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!activeId) return;
    let active = true;
    Promise.all([
      api<Feature>("/features/" + activeId),
      api<Run[]>("/features/" + activeId + "/runs"),
    ]).then(([item, history]) => {
      if (!active) return;
      setFeature(item);
      setRuns(history);
    }).catch((failure: Error) => {
      if (active) setError(failure.message);
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [activeId]);

  useEffect(() => {
    if (!highlight) return;
    const target = document.getElementById(highlight);
    const script = target?.closest("details");
    if (script) script.open = true;
    target?.focus();
  }, [tab, highlight]);

  function choose(id: string) {
    if (id === activeId || !confirmDraftExit()) return;
    setError("");
    setLoading(true);
    setTab("delivery");
    setHighlight("");
    setActiveId(id);
  }

  function confirmDraftExit() {
    return !draftDirty || window.confirm("Discard your unsaved Python changes?");
  }

  function openForm(spec: FormSpec) {
    setError("");
    setForm(spec);
  }

  function closeForm() {
    setError("");
    setForm(null);
  }

  async function mutate(operation: () => Promise<void>) {
    if (saving) return;
    setError("");
    setSaving(true);
    try {
      await operation();
      setForm(null);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function refresh(id: string) {
    const item = await api<Feature>("/features/" + id);
    setFeature(item);
    setFeatures((items) => items.map((existing) => existing.id === id ? item : existing));
    setReviewRevision((value) => value + 1);
  }

  function update(path: string, payload: object, method = "PATCH") {
    if (!feature) return;
    void mutate(async () => {
      await api(path, method, payload);
      try {
        await refresh(feature.id);
      } catch {
        setError("Saved. Reload the page to see the latest changes.");
      }
    });
  }

  function submit(data: FormData) {
    const payload = Object.fromEntries(data);
    if (form?.type === "feature") {
      void mutate(async () => {
        const item = await api<Feature>("/features", "POST", payload);
        setFeatures((items) => [...items, item]);
        setFeature(item);
        setRuns([]);
        setActiveId(item.id);
        setTab("delivery");
        setHighlight("");
      });
      return;
    }
    if (!feature || !form) return;

    const path = "/features/" + feature.id;
    switch (form.type) {
      case "story":
        update(path + "/stories", payload, "POST");
        break;
      case "subtask":
        update("/stories/" + form.storyId + "/subtasks", payload, "POST");
        break;
      case "script":
        update(path + "/scripts", {
          title: payload.title,
          requirement_ids: data.getAll("requirement_ids"),
          ...(payload.runtime
            ? { program: { runtime: payload.runtime, commit_sha: payload.commit_sha, path: payload.path } }
            : { source: payload.source }),
        }, "POST");
        break;
      case "finding":
        update(path + "/findings", payload, "POST");
        break;
      case "code-link":
        update("/requirements/" + form.requirementId + "/code-links", {
          ...payload,
          start_line: Number(data.get("start_line")),
          end_line: Number(data.get("end_line")),
        }, "POST");
        break;
      case "release":
        void mutate(async () => {
          await api(path + "/releases", "POST", {
            ...payload, mapping_id: payload.mapping_id || null,
            quality_policy_id: payload.quality_policy_id || null,
          });
          setReleaseRevision((revision) => revision + 1);
        });
        break;
      case "run":
        void mutate(async () => {
          const result = await api<Run>("/scripts/" + form.scriptId + "/runs", "POST", payload);
          setRuns((history) => [result, ...history]);
          setTab("runs");
        });
        break;
    }
  }

  const shown = feature?.id === activeId ? feature : null;
  const requirements = shown ? requirementsOf(shown) : [];
  const author = session.roles.includes("author");
  const validator = session.roles.includes("validator");
  const operator = session.roles.includes("operator");

  return (
    <>
      <header className="topbar">
        <span className="brand-icon"><Workflow size={20} /></span>
        <span>ETL Workbench</span>
        <div className="operator-menu">
          <span title={session.roles.join(", ")}>{session.username}</span>
          <button className="button secondary" onClick={() => {
            if (confirmDraftExit()) void signOut().catch((failure: Error) => setError(failure.message));
          }}>
            Sign out
          </button>
        </div>
      </header>
      <div className="shell">
        <aside className="sidebar" aria-label="Features">
          <div className="sidebar-heading">
            <h2>Features</h2>
            {author && <button className="icon-button" aria-label="New Feature" disabled={!ready || saving} onClick={() => openForm({ type: "feature" })}>
              <Plus size={18} />
            </button>}
          </div>
          <nav className="feature-nav" aria-label="Feature list">
            {features.map((item) => (
              <button key={item.id} className={item.id === activeId ? "current" : ""}
                aria-current={item.id === activeId ? "page" : undefined}
                disabled={saving} onClick={() => choose(item.id)}>
                <LayoutList size={16} />
                <span>{item.title}</span>
                <span className={"indicator status-" + item.status} title={workStates[item.status]} />
              </button>
            ))}
            {ready && !features.length && <p className="muted">No features yet.</p>}
          </nav>
        </aside>
        <main className="content">
          {error && !form && <p className="error" role="alert">{error}</p>}
          {loading && !shown && <p role="status" className="muted">Loading workspace…</p>}
          {ready && !loading && !activeId && (
            <section className="empty-workspace">
              <span className="empty-icon"><GitPullRequest size={26} /></span>
              <h1>{author ? "Create your first feature" : "No features yet"}</h1>
              {author && <>
                <p>Organize user stories and technical requirements with a linked Validation Epic.</p>
                <button className="button primary" onClick={() => openForm({ type: "feature" })}>
                  <Plus size={16} /> New Feature
                </button>
              </>}
            </section>
          )}
          {shown && (
            <>
              <div className="feature-heading">
                <div>
                  <h1>{shown.title}</h1>
                  {shown.description && <p className="description">{shown.description}</p>}
                </div>
                <StatusSelect states={workStates} value={shown.status} label="Feature status" disabled={!author}
                  update={(status) => update("/features/" + shown.id + "/status", { status })} />
              </div>
              <nav className="tabbar" aria-label="Feature views">
                {tabs.map(({ id, label, icon: Icon }) => (
                  <button key={id} aria-current={tab === id ? "page" : undefined}
                    onClick={() => {
                      if (id !== tab && !confirmDraftExit()) return;
                      setTab(id); setHighlight(""); setLakehouseDataset(""); setPipelineBatch("");
                    }}>
                    <Icon size={16} /> {label}
                  </button>
                ))}
              </nav>
              {tab === "delivery" && (
                <section aria-labelledby="delivery-title">
                  <div className="section-heading">
                    <h2 id="delivery-title">User stories</h2>
                    {author && <button className="button primary" onClick={() => openForm({ type: "story" })}>
                      <Plus size={16} /> Add Story
                    </button>}
                  </div>
                  {shown.stories.length === 0 && <p className="empty-panel">No user stories yet.</p>}
                  {shown.stories.map((story) => (
                    <article className="panel story" key={story.id}>
                      <div className="item-heading">
                        <div>
                          <h3>{story.title}</h3>
                          {story.description && <p className="description">{story.description}</p>}
                        </div>
                        <StatusSelect states={workStates} value={story.status} label={story.title + " status"} disabled={!author}
                          update={(status) => update("/stories/" + story.id + "/status", { status })} />
                      </div>
                      {story.subtasks.map((subtask) => (
                        <div className="subtask item-heading" key={subtask.id} id={subtask.id} tabIndex={-1}>
                          <div>
                            <span className="item-type">{subtaskKinds[subtask.kind]}</span>
                            <h4>{subtask.title}</h4>
                            {subtask.description && <p className="description">{subtask.description}</p>}
                            <div className="links linked-scripts">
                              {shown.scripts.filter((script) => script.requirement_ids.includes(subtask.id)).map((script) => (
                                <button className="link-button" key={script.id} onClick={() => {
                                  setHighlight(script.id);
                                  setTab("validation");
                                }}>
                                  <Code2 size={13} /> {script.title}
                                </button>
                              ))}
                            </div>
                            {subtask.kind === "technical_requirement" && (
                              <div className="requirement-code">
                                {subtask.code_links.map((link) => <CodeLinkPreview key={link.id} link={link} />)}
                                {author && <button className="button secondary" onClick={() => openForm({
                                  type: "code-link", requirementId: subtask.id,
                                })}><Link2 size={14} /> Link Git Code</button>}
                              </div>
                            )}
                          </div>
                          <StatusSelect states={workStates} value={subtask.status} label={subtask.title + " status"} disabled={!author}
                            update={(status) => update("/subtasks/" + subtask.id + "/status", { status })} />
                        </div>
                      ))}
                      {author && <button className="button secondary add-subtask" onClick={() => openForm({ type: "subtask", storyId: story.id })}>
                        <Plus size={15} /> Add Subtask
                      </button>}
                    </article>
                  ))}
                </section>
              )}
              {tab === "validation" && (
                <section aria-labelledby="validation-title">
                  <div className="section-heading">
                    <h2 id="validation-title">Validation tasks</h2>
                    <span className="muted">{shown.validation_epic.tasks.filter((task) => task.status === "complete").length} of {shown.validation_epic.tasks.length} complete</span>
                  </div>
                  {shown.validation_epic.tasks.map((task) => (
                    <article className="panel validation-task" key={task.id}>
                      <div className="item-heading">
                        <h3>{stages[task.stage]}</h3>
                        {task.stage !== "script_plan" && task.stage !== "final_review" && (
                          <StatusSelect states={taskStates} value={task.status} label={stages[task.stage] + " status"} disabled={!validator}
                            update={(status) => update("/validation-tasks/" + task.id + "/status", { status })} />
                        )}
                      </div>
                      {task.stage === "script_plan" && (
                        <Plan key={task.id + task.status + task.completion_note} plan={task} saving={saving} editable={validator}
                          save={(status, completion_note) => update("/features/" + shown.id + "/script-plan", { status, completion_note }, "PUT")} />
                      )}
                      {task.stage === "script_execution" && (
                        <>
                          {shown.scripts.map((script) => (
                            <details className="script" key={script.id}>
                              <summary id={script.id}><Code2 size={16} />{script.title}</summary>
                              <div className="script-body">
                                <div className="links">
                                  {requirements.filter((requirement) => script.requirement_ids.includes(requirement.id)).map((requirement) => (
                                    <button className="link-button" key={requirement.id} onClick={() => {
                                      setHighlight(requirement.id);
                                      setTab("delivery");
                                    }}>
                                      {requirement.title} <ArrowUpRight size={13} />
                                    </button>
                                  ))}
                                </div>
                                <pre className="code">{script.source}</pre>
                                {script.program ? <ScriptProgramControls featureId={shown.id} scriptId={script.id}
                                  program={script.program} session={session} onApproved={() => refresh(shown.id)}
                                  onQueued={() => setTab("runs")} /> : validator && <button className="button secondary" onClick={() => openForm({
                                  type: "run", scriptId: script.id, scriptTitle: script.title,
                                })}>Record Run</button>}
                              </div>
                            </details>
                          ))}
                          {validator && requirements.length === 0 && <p className="muted">A script needs a linked technical requirement.</p>}
                          {validator && <button className="button secondary task-action" disabled={requirements.length === 0}
                            onClick={() => openForm({ type: "script" })}>
                            <Plus size={15} /> Add Test Script
                          </button>}
                          <SqlValidation key={shown.id} featureId={shown.id} requirements={requirements} validator={validator}
                            onEvidenceChanged={() => refresh(shown.id)}
                            openRequirement={(id) => { setHighlight(id); setTab("delivery"); }} />
                        </>
                      )}
                      {task.stage === "script_findings" && (
                        <>
                          {shown.findings.map((finding) => (
                            <div className="subtask item-heading" key={finding.id} id={finding.id} tabIndex={-1}>
                              <div>
                                <h4>{finding.title}</h4>
                                {finding.description && <p className="description">{finding.description}</p>}
                              </div>
                              <StatusSelect states={taskStates} value={finding.status} label={finding.title + " status"} disabled={!validator}
                                update={(status) => update("/findings/" + finding.id + "/status", { status })} />
                            </div>
                          ))}
                          {validator && <button className="button secondary task-action" onClick={() => openForm({ type: "finding" })}>
                            <Plus size={15} /> Add Finding
                          </button>}
                        </>
                      )}
                      {task.stage === "final_review" && (
                        <FinalReview key={shown.id} featureId={shown.id} taskId={task.id} validator={validator}
                          revision={reviewRevision} syncFeature={() => refresh(shown.id)}
                          openRequirement={(id) => { setHighlight(id); setTab("delivery"); }}
                          openFinding={(id) => document.getElementById(id)?.focus()} />
                      )}
                    </article>
                  ))}
                </section>
              )}
              {tab === "code" && (
                <Suspense fallback={<p role="status" className="muted">Loading Python editor…</p>}>
                  <CodeDrafts key={shown.id} featureId={shown.id} author={author} requirements={requirements}
                    dirty={draftDirty} onDirty={setDraftDirty} onLink={() => refresh(shown.id)}
                    startScript={validator && requirements.length ? (commitSha, jobPath) => {
                      setTab("validation");
                      openForm({ type: "script", commitSha, jobPath });
                    } : undefined}
                    startRelease={(commitSha, jobPath) => {
                      setTab("releases");
                      openForm({ type: "release", commitSha, jobPath });
                    }} />
                </Suspense>
              )}
              {tab === "releases" && (
                <ReleasePanel
                  key={shown.id}
                  featureId={shown.id}
                  revision={releaseRevision}
                  session={session}
                  createRelease={() => openForm({ type: "release" })}
                />
              )}
              {tab === "mappings" && <MappingWorkbench key={shown.id} featureId={shown.id} editable={author} />}
              {tab === "lakehouse" && <LakehouseWorkbench key={shown.id} featureId={shown.id} initialDatasetId={lakehouseDataset} />}
              {tab === "schedule" && <ScheduleWorkbench key={shown.id} featureId={shown.id} editable={operator} />}
              {tab === "queries" && <SnapshotQueries key={shown.id} featureId={shown.id} author={author} />}
              {tab === "quality" && (
                <QualityWorkbench key={shown.id} featureId={shown.id} requirements={requirements} canAuthor={author} canTriage={validator}
                  openDataset={(id) => { setLakehouseDataset(id); setTab("lakehouse"); }}
                  openRequirement={(id) => { setHighlight(id); setTab("delivery"); }} />
              )}
              {tab === "ingestion" && (
                <IngestionWorkbench key={shown.id} featureId={shown.id} canOperate={operator} canReview={validator}
                  openBatch={(id) => { setPipelineBatch(id); setTab("pipeline"); }} />
              )}
              {tab === "pipeline" && <DevelopmentPipeline key={shown.id} featureId={shown.id} initialBatchId={pipelineBatch} canUpload={operator} />}
              {tab === "production" && <ProductionPipeline key={shown.id} featureId={shown.id} operator={operator} />}
              {tab === "runs" && (
                <section aria-labelledby="runs-title">
                  <div className="section-heading"><h2 id="runs-title">Script runs</h2></div>
                  <ScriptExecutionHistory key={shown.id} featureId={shown.id} validator={validator}
                    openScript={(id) => { setHighlight(id); setTab("validation"); }} />
                  <h3>Manually recorded runs</h3>
                  {runs.length === 0 && <p className="muted">No manually recorded runs yet.</p>}
                  {runs.map((run) => (
                    <article className="panel item-heading" key={run.id}>
                      <div>
                        <h3>{run.script_title}</h3>
                        <p className="muted">{new Date(run.created_at).toLocaleString()}</p>
                        {run.notes && <p className="description">{run.notes}</p>}
                      </div>
                      <span className={"status status-" + run.outcome}>{outcomes[run.outcome]}</span>
                    </article>
                  ))}
                </section>
              )}
            </>
          )}
        </main>
      </div>
      {form && <WorkForm spec={form} featureId={shown?.id} requirements={requirements} saving={saving} error={error}
        close={closeForm} submit={submit} />}
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <SessionGate>{(session, signOut) => <App session={session} signOut={signOut} />}</SessionGate>,
);
