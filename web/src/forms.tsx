import { X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ReleaseVersionSelect } from "./mapping-select";
import { outcomes, subtaskKinds, type Requirement } from "./model";

export type FormSpec =
  | { type: "feature" | "story" | "finding" }
  | { type: "script"; commitSha?: string; jobPath?: string }
  | { type: "release"; commitSha?: string; jobPath?: string }
  | { type: "subtask"; storyId: string }
  | { type: "code-link"; requirementId: string }
  | { type: "run"; scriptId: string; scriptTitle: string };

const titles = {
  feature: "New Feature",
  story: "New User Story",
  subtask: "New Story Subtask",
  script: "Add Test Script",
  finding: "Add Finding",
  run: "Record Script Run",
  "code-link": "Link Git Code",
  release: "New Release Candidate",
};

export function WorkForm({
  spec,
  featureId,
  requirements,
  saving,
  error,
  close,
  submit,
}: {
  spec: FormSpec;
  featureId?: string;
  requirements: Requirement[];
  saving: boolean;
  error: string;
  close: () => void;
  submit: (data: FormData) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [gitScript, setGitScript] = useState(spec.type === "script" && Boolean(spec.commitSha));
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    submit(new FormData(event.currentTarget));
  }

  return (
    <dialog
      ref={dialog}
      className="dialog"
      aria-labelledby="form-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!saving) close();
      }}
    >
      <div className="dialog-header">
        <h2 id="form-title">{titles[spec.type]}</h2>
        <button className="icon-button" aria-label="Close form" onClick={close} disabled={saving}>
          <X size={18} />
        </button>
      </div>
      <form className="dialog-form" onSubmit={onSubmit}>
        {spec.type === "code-link" ? (
          <>
            <GitCommitInput />
            <label>File path in Git<input name="path" required maxLength={512} /></label>
            <div className="form-grid">
              <label>Start line<input name="start_line" type="number" required min={1} max={1000000} /></label>
              <label>End line<input name="end_line" type="number" required min={1} max={1000000} /></label>
            </div>
          </>
        ) : spec.type === "release" ? (
          <>
            <label>
              Version
              <input name="version" required maxLength={48} placeholder="0.2.0" autoFocus />
            </label>
            <GitCommitInput commit={spec.commitSha} />
            {featureId && <><ReleaseVersionSelect featureId={featureId} kind="mapping" />
              <ReleaseVersionSelect featureId={featureId} kind="quality" /></>}
            <label>
              PySpark job path
              <input name="job_path" required maxLength={512} placeholder="examples/normalize_customers.py"
                defaultValue={spec.jobPath} readOnly={Boolean(spec.jobPath)} />
            </label>
            <label>
              CSV input path
              <input name="input_path" required maxLength={512} placeholder="examples/customers.csv" />
            </label>
            <label>
              Expected JSONL output path
              <input name="expected_path" required maxLength={512} placeholder="examples/customers.expected.jsonl" />
            </label>
            <label>
              Local Spark image ID
              <input name="image_id" required pattern="sha256:[a-f0-9]{64}" placeholder="sha256:…" />
            </label>
          </>
        ) : spec.type === "run" ? (
          <>
            <p className="muted">{spec.scriptTitle}</p>
            <label>
              Outcome
              <select name="outcome">
                {Object.entries(outcomes).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
            </label>
            <label>
              Evidence notes
              <textarea name="notes" maxLength={5000} rows={4} />
            </label>
          </>
        ) : (
          <>
            <label>
              Title
              <input name="title" required maxLength={160} autoFocus />
            </label>
            {spec.type === "subtask" && (
              <label>
                Type
                <select name="kind">
                  {Object.entries(subtaskKinds).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </label>
            )}
            {spec.type === "script" ? (
              <>
                <label>Script source
                  <select value={gitScript ? "git" : "manual"} onChange={(event) => setGitScript(event.target.value === "git")}>
                    <option value="manual">Manual execution</option>
                    <option value="git">Committed Git file</option>
                  </select>
                </label>
                {gitScript ? (
                  <>
                    <div className="form-grid">
                      <label>Runtime
                        <select name="runtime">
                          <option value="python">Python</option>
                          <option value="pyspark">PySpark</option>
                        </select>
                      </label>
                      <label>File path in Git<input name="path" defaultValue={spec.jobPath} required maxLength={512} /></label>
                    </div>
                    <GitCommitInput commit={spec.commitSha} />
                  </>
                ) : <label>Python / PySpark script
                  <textarea name="source" required maxLength={100000} rows={7} className="code" />
                </label>}
                <fieldset className="requirement-options">
                  <legend>Technical requirements</legend>
                  {requirements.map((requirement) => (
                    <label className="check-option" key={requirement.id}>
                      <input type="checkbox" name="requirement_ids" value={requirement.id} />
                      <span>{requirement.title}<small>{requirement.storyTitle}</small></span>
                    </label>
                  ))}
                </fieldset>
              </>
            ) : (
              <label>
                Description
                <textarea name="description" maxLength={5000} rows={4} />
              </label>
            )}
          </>
        )}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="dialog-actions">
          <button type="button" className="button secondary" onClick={close} disabled={saving}>
            Cancel
          </button>
          <button type="submit" className="button primary" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
    </dialog>
  );
}


function GitCommitInput({ commit }: { commit?: string }) {
  return (
    <label>
      Git commit SHA
      <input name="commit_sha" required pattern="[a-f0-9]{40}|[a-f0-9]{64}" autoComplete="off"
        defaultValue={commit} readOnly={Boolean(commit)} />
    </label>
  );
}
