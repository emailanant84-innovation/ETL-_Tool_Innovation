import { useEffect, useState } from "react";
import { api } from "./model";

export type Version = { name: string; version: string; id: string };

export function versionLabel(item: Version) {
  return item.name + " · " + item.version;
}

export function ReleaseVersionSelect({ featureId, kind }: { featureId: string; kind: "mapping" | "quality" }) {
  const mapping = kind === "mapping";
  const title = mapping ? "Mapping version" : "Quality policy";
  const endpoint = "/features/" + featureId + (mapping ? "/mappings" : "/quality/policies");
  const [mappings, setMappings] = useState<Version[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api<{ mappings: Version[] } | Version[]>(endpoint)
      .then((result) => { if (active) setMappings(Array.isArray(result) ? result : result.mappings); })
      .catch(() => { if (active) setError(title + " choices could not be loaded. Reopen this form to retry."); });
    return () => { active = false; };
  }, [endpoint, title]);

  return (
    <>
      <label>
        {title}
        <select name={mapping ? "mapping_id" : "quality_policy_id"} defaultValue="">
          <option value="">{mapping ? "Raw CSV input" : "No release quality policy"}</option>
          {mappings.map((mapping) => <option key={mapping.id} value={mapping.id}>{versionLabel(mapping)}</option>)}
        </select>
      </label>
      {error && <p className="error" role="alert">{error}</p>}
    </>
  );
}
