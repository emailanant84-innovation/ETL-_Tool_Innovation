import { X } from "lucide-react";
import { useEffect, useRef, type FormEvent } from "react";
import { outcomes, subtaskKinds, type Requirement } from "./model";

export type FormSpec =
  | { type: "feature" | "story" | "script" | "finding" }
  | { type: "subtask"; storyId: string }
  | { type: "run"; scriptId: string; scriptTitle: string };

const titles = {
  feature: "New Feature",
  story: "New User Story",
  subtask: "New Story Subtask",
  script: "Add Test Script",
  finding: "Add Finding",
  run: "Record Script Run",
};

export function WorkForm({
  spec,
  requirements,
  saving,
  error,
  close,
  submit,
}: {
  spec: FormSpec;
  requirements: Requirement[];
  saving: boolean;
  error: string;
  close: () => void;
  submit: (data: FormData) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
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
        {spec.type === "run" ? (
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
                <label>
                  Python / PySpark script
                  <textarea name="source" required maxLength={100000} rows={7} className="code" />
                </label>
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
