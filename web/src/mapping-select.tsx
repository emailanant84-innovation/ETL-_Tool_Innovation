import { useEffect, useState } from "react";
import { api } from "./model";

export type Version = { name: string; version: string; id: string };

export function versionLabel(item: Version) {
  return item.name + " · " + item.version;
}

export function ReleaseMappingSelect({ featureId }: { featureId: string }) {
  const [mappings, setMappings] = useState<Version[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api<{ mappings: Version[] }>("/features/" + featureId + "/mappings")
      .then((result) => { if (active) setMappings(result.mappings); })
      .catch(() => { if (active) setError("Mapping versions could not be loaded. Reopen this form to retry."); });
    return () => { active = false; };
  }, [featureId]);

  return (
    <>
      <label>
        Mapping version
        <select name="mapping_id" defaultValue="">
          <option value="">Raw CSV input</option>
          {mappings.map((mapping) => <option key={mapping.id} value={mapping.id}>{versionLabel(mapping)}</option>)}
        </select>
      </label>
      {error && <p className="error" role="alert">{error}</p>}
    </>
  );
}
