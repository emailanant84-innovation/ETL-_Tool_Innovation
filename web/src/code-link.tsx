import { Code2 } from "lucide-react";
import { useState } from "react";
import { api, type CodeLink } from "./model";

export function CodeLinkPreview({ link }: { link: CodeLink }) {
  const [source, setSource] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (source !== null) return;
    setLoading(true);
    setError("");
    try {
      setSource((await api<{ source: string }>("/code-links/" + link.id)).source);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setLoading(false);
    }
  }

  const label = link.path + ":" + link.start_line + "–" + link.end_line;
  return (
    <div className="code-link">
      <button className="link-button" disabled={loading} aria-expanded={open} onClick={toggle}>
        <Code2 size={14} /> <span>{label}</span>
      </button>
      {open && (
        <>
          <p className="muted code git-digest">{link.commit_sha}</p>
          {loading && <p role="status">Loading code…</p>}
          {error && <p className="error" role="alert">{error}</p>}
          {source !== null && <pre className="code">{source}</pre>}
        </>
      )}
    </div>
  );
}
