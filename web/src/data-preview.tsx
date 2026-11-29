import { useEffect, useState } from "react";
import { api } from "./model";

type Preview = { columns: string[]; rows: unknown[][]; total_columns: number; total_rows: number };

function displayCell(cell: unknown): string {
  if (cell === null) return "NULL";
  return typeof cell === "object" ? JSON.stringify(cell) : String(cell);
}

export function TablePreview({ path, label }: { path: string; label: string }) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    api<Preview>(path)
      .then((result) => { if (active) setPreview(result); })
      .catch((failure: Error) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, [path]);

  if (error) return <p className="error" role="alert">{error}</p>;
  if (!preview) return <p className="muted" role="status">Loading rows…</p>;
  if (!preview.total_rows) return <p className="muted">This snapshot has zero rows.</p>;

  return (
    <>
      <p className="muted preview-count">
        {preview.rows.length} of {preview.total_rows} rows · {preview.columns.length} of {preview.total_columns} columns
      </p>
      <RowsTable columns={preview.columns} rows={preview.rows} label={label} />
    </>
  );
}

export function RowsTable({ columns, rows, label }: { columns: string[]; rows: unknown[][]; label: string }) {
  return (
    <div className="preview-table" tabIndex={0} aria-label={label + " table"}>
      <table aria-label={label}>
        <thead><tr>{columns.map((column, index) => <th key={index} scope="col">{column}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>{row.map((cell, position) => (
              <td key={position}>{displayCell(cell)}</td>
            ))}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
