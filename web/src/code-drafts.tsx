import { python } from "@codemirror/lang-python";
import { Compartment, EditorState } from "@codemirror/state";
import { basicSetup, EditorView } from "codemirror";
import { GitCommitHorizontal, Link2, Plus, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, type Requirement } from "./model";

type DraftSummary = {
  id: string;
  title: string;
  job_path: string;
  base_commit: string;
};

type Draft = DraftSummary & {
  branch: string;
  creator: string;
  head: string;
  file_exists: boolean;
  source: string;
  history: { commit: string; author: string; date: string; message: string }[];
};

type Diff = { content: string; truncated: boolean };
type LineRange = { start: number; end: number };

function PythonEditor({ initial, editable, onChange, onSelect }: {
  initial: string;
  editable: boolean;
  onChange: (source: string) => void;
  onSelect: (range: LineRange) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const editor = useRef<EditorView>(null);
  const [access] = useState(() => new Compartment());

  useEffect(() => {
    const view = new EditorView({
      doc: initial,
      parent: container.current!,
      extensions: [
        basicSetup,
        python(),
        access.of([]),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) onChange(update.state.doc.toString());
          if (update.docChanged || update.selectionSet) {
            const { from, to } = update.state.selection.main;
            onSelect({
              start: update.state.doc.lineAt(from).number,
              end: update.state.doc.lineAt(Math.max(from, to - 1)).number,
            });
          }
        }),
      ],
    });
    editor.current = view;
    return () => {
      editor.current = null;
      view.destroy();
    };
  }, [initial, access, onChange, onSelect]);

  useEffect(() => {
    editor.current?.dispatch({
      effects: access.reconfigure([
        EditorView.editable.of(editable),
        EditorState.readOnly.of(!editable),
        EditorView.contentAttributes.of({
          "aria-label": "Python source",
          "aria-readonly": String(!editable),
          tabindex: "0",
        }),
      ]),
    });
  }, [initial, editable, access]);

  return <div className="python-editor" ref={container} />;
}

type UseCommit = (commit: string, path: string) => void;

function DraftEditor({ draft, author, requirements, onSave, onDirty, onBusy, onLink, startRelease, startScript }: {
  draft: Draft;
  author: boolean;
  requirements: Requirement[];
  onSave: (draft: Draft) => void;
  onDirty: (dirty: boolean) => void;
  onBusy: (busy: boolean) => void;
  onLink: () => Promise<void>;
  startRelease: UseCommit;
  startScript?: UseCommit;
}) {
  const [source, setSource] = useState(draft.source);
  const [range, setRange] = useState<LineRange>({ start: 1, end: 1 });
  const [diff, setDiff] = useState<Diff | null>(null);
  const [diffLabel, setDiffLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const dirty = source !== draft.source;
  const canUseCommit = draft.file_exists && !dirty && !busy;
  const rangeLabel = range.start === range.end ? "Line " + range.start : "Lines " + range.start + "–" + range.end;
  const lastLine = source.replace(/\n$/, "").split("\n").length;

  useEffect(() => {
    onDirty(dirty);
    return () => onDirty(false);
  }, [dirty, onDirty]);

  async function action(operation: () => Promise<void>) {
    setError("");
    setNotice("");
    setBusy(true);
    onBusy(true);
    try {
      await operation();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
      onBusy(false);
    }
  }

  function commit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = String(new FormData(event.currentTarget).get("message"));
    void action(async () => {
      onSave(await api<Draft>("/code-drafts/" + draft.id + "/commits", "POST", {
        expected_head: draft.head, source, message,
      }));
    });
  }

  function link(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const requirement = String(new FormData(event.currentTarget).get("requirement"));
    void action(async () => {
      await api("/requirements/" + requirement + "/code-links", "POST", {
        commit_sha: draft.head, path: draft.job_path, start_line: range.start, end_line: range.end,
      });
      setNotice(rangeLabel + " linked to the requirement.");
      await onLink();
    });
  }

  function showDiff(revision?: string) {
    void action(async () => {
      const query = revision ? "?commit=" + revision : "?commit=" + draft.head + "&from_base=true";
      setDiff(await api<Diff>("/code-drafts/" + draft.id + "/diff" + query));
      setDiffLabel(revision ? "Changes in " + revision.slice(0, 10) : "Changes from base commit");
    });
  }

  return (
    <>
      <section className="panel draft-editor" aria-label="Draft editor">
        <div className="item-heading">
          <h3 className="code draft-path">{draft.job_path}</h3>
          {dirty && <span className="status status-todo">Unsaved changes</span>}
        </div>
        <PythonEditor initial={draft.source} editable={author && !busy} onChange={setSource} onSelect={setRange} />
        {error && <p className="error" role="alert">{error}</p>}
        {notice && <p className="muted" role="status">{notice}</p>}
        {author && (
          <form className="draft-form-row" onSubmit={commit}>
            <label>Commit message<input name="message" required maxLength={120} /></label>
            <button className="button primary" disabled={busy || (!dirty && draft.file_exists)}>
              <GitCommitHorizontal size={16} /> Commit Draft
            </button>
          </form>
        )}
        <div className="draft-actions">
          <button className="button secondary" disabled={busy} onClick={() => showDiff()}>Compare with Base</button>
          {author && (
            <button className="button secondary" disabled={!canUseCommit}
              onClick={() => startRelease(draft.head, draft.job_path)}>Create Release Candidate</button>
          )}
          {startScript && <button className="button secondary" disabled={!canUseCommit}
            onClick={() => startScript(draft.head, draft.job_path)}>Add as Test Script</button>}
        </div>
        {author && requirements.length > 0 && (
          <form className="draft-form-row" onSubmit={link}>
            <label>Technical requirement
              <select name="requirement" defaultValue="" required>
                <option value="" disabled>Select a requirement</option>
                {requirements.map((item) => <option key={item.id} value={item.id}>{item.storyTitle} · {item.title}</option>)}
              </select>
            </label>
            <button className="button secondary"
              disabled={!canUseCommit || range.end > lastLine || range.end - range.start >= 500}>
              <Link2 size={15} /> Link {rangeLabel}
            </button>
          </form>
        )}
      </section>
      {diff && <section className="panel draft-diff" aria-label={diffLabel}>
        <div className="item-heading">
          <h3>{diffLabel}</h3>
          <button className="button secondary" onClick={() => setDiff(null)}>Close Diff</button>
        </div>
        {diff.content ? <pre className="code">{diff.content}</pre> : <p className="muted">No committed differences.</p>}
        {diff.truncated && <p className="muted">Showing the first 128,000 characters of the diff.</p>}
      </section>}
      <section className="panel" aria-label="Git history">
        <h3>Git history</h3>
        <dl className="manifest-files">
          <dt>Created by</dt><dd>{draft.creator}</dd>
          <dt>Draft branch</dt><dd className="code">{draft.branch}</dd>
          <dt>Base commit</dt><dd className="code">{draft.base_commit}</dd>
          <dt>Current commit</dt><dd className="code">{draft.head}</dd>
        </dl>
        {!draft.history.length && <p className="muted">No draft commits yet.</p>}
        {draft.history.map((entry) => (
          <div className="subtask item-heading" key={entry.commit}>
            <div>
              <h4>{entry.message}</h4>
              <p className="muted">{entry.author} · {new Date(entry.date).toLocaleString()}</p>
              <code className="git-digest">{entry.commit}</code>
            </div>
            <button className="button secondary" disabled={busy}
              onClick={() => showDiff(entry.commit)}>View Diff</button>
          </div>
        ))}
      </section>
    </>
  );
}

export default function CodeDrafts({ featureId, author, requirements, dirty, onDirty, onLink, startRelease, startScript }: {
  featureId: string;
  author: boolean;
  requirements: Requirement[];
  dirty: boolean;
  onDirty: (dirty: boolean) => void;
  onLink: () => Promise<void>;
  startRelease: UseCommit;
  startScript?: UseCommit;
}) {
  const [items, setItems] = useState<DraftSummary[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(true);
  const [editorBusy, setEditorBusy] = useState(false);
  const [error, setError] = useState("");
  const path = "/features/" + featureId + "/code-drafts";

  useEffect(() => {
    let active = true;
    api<DraftSummary[]>(path)
      .then(async (drafts) => {
        if (!active) return;
        setItems(drafts);
        if (!drafts.length) return;
        const first = await api<Draft>("/code-drafts/" + drafts[0].id);
        if (active) setDraft(first);
      })
      .catch((failure: Error) => { if (active) setError(failure.message); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [path]);

  async function openDraft(id: string) {
    if (dirty && !window.confirm("Discard your unsaved Python changes?")) return;
    setBusy(true);
    setError("");
    try {
      setDraft(await api<Draft>("/code-drafts/" + id));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (dirty && !window.confirm("Discard your unsaved Python changes?")) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      const created = await api<Draft>(path, "POST", {
        title: form.get("title"), job_path: form.get("job_path"),
        base_commit: form.get("base_commit") || null, new_file: form.get("file_mode") === "new",
      });
      setItems((existing) => [created, ...existing]);
      setDraft(created);
      setCreating(false);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="code-drafts-heading">
      <div className="section-heading">
        <h2 id="code-drafts-heading">Python &amp; PySpark drafts</h2>
        {author && <button className="button primary" disabled={creating || busy || editorBusy}
          onClick={() => setCreating(true)}><Plus size={16} /> New Draft</button>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {creating && (
        <form className="panel mapping-form" onSubmit={(event) => void create(event)}>
          <div className="form-grid">
            <label>Draft name<input name="title" maxLength={120} required autoFocus /></label>
            <label>Python file path<input name="job_path" maxLength={512} required placeholder="jobs/transform.py" /></label>
            <label>Base commit SHA<input name="base_commit" placeholder="Repository HEAD"
              pattern="[a-f0-9]{40}|[a-f0-9]{64}" /></label>
            <label>File mode<select name="file_mode">
              <option value="existing">Edit existing Python file</option>
              <option value="new">Create new Python file</option>
            </select></label>
          </div>
          <div className="draft-actions">
            <button type="button" className="button secondary" disabled={busy} onClick={() => setCreating(false)}>Cancel</button>
            <button className="button primary" disabled={busy || editorBusy}>Create Draft</button>
          </div>
        </form>
      )}
      {items.length > 0 && (
        <div className="panel draft-select">
          <label>Draft<select value={draft?.id ?? ""} disabled={busy || editorBusy}
            onChange={(event) => void openDraft(event.target.value)}>
            {!draft && <option value="" disabled>Select a draft</option>}
            {items.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>
          <button className="icon-button" aria-label="Reload draft" disabled={!draft || busy || editorBusy}
            onClick={() => draft && void openDraft(draft.id)}><RefreshCw size={16} /></button>
        </div>
      )}
      {busy && <p role="status" className="muted">Loading draft…</p>}
      {!busy && !items.length && !creating && !error && <p className="empty-panel">No Python drafts yet.</p>}
      {draft && !busy && (
        <DraftEditor key={draft.id + draft.head} draft={draft} author={author} requirements={requirements}
          onSave={setDraft} onDirty={onDirty} onBusy={setEditorBusy} onLink={onLink} startRelease={startRelease} startScript={startScript} />
      )}
    </section>
  );
}
