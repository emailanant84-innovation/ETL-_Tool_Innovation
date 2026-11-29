import { ExternalLink, GitPullRequest, Tag } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "./model";

type Delivery = {
  configured: boolean;
  target_branch: string;
  review: {
    branch: string;
    compare_url: string | null;
    publisher: string;
    published_at: string | null;
  } | null;
  promotion: {
    tag: string;
    tag_sha: string | null;
    verification_id: string;
    review_tip_sha: string;
    promoter: string;
    requested_at: string;
    promoted_at: string | null;
  } | null;
};

export function ReleaseDelivery({ releaseId, canPublish, canPromote, verified }: {
  releaseId: string;
  canPublish: boolean;
  canPromote: boolean;
  verified: boolean;
}) {
  const [opened, setOpened] = useState(false);
  const [delivery, setDelivery] = useState<Delivery | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const path = "/releases/" + releaseId + "/delivery";

  useEffect(() => {
    if (!opened) return;
    let active = true;
    api<Delivery>(path)
      .then((result) => { if (active) setDelivery(result); })
      .catch((failure: Error) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, [opened, path]);

  async function change(action: "review" | "promote") {
    setError("");
    setBusy(true);
    try {
      setDelivery(await api<Delivery>(path + "/" + action, "POST"));
    } catch (failure) {
      setError((failure as Error).message);
      try {
        setDelivery(await api<Delivery>(path));
      } catch {
        // Keep the action error if the status refresh also fails.
      }
    } finally {
      setBusy(false);
    }
  }

  const review = delivery?.review;
  const promotion = delivery?.promotion;
  const published = Boolean(review?.published_at);

  return (
    <details className="manifest-detail release-delivery" onToggle={(event) => {
      setOpened(event.currentTarget.open);
      if (event.currentTarget.open) setError("");
    }}>
      <summary>Remote review and production</summary>
      {opened && (
        <div className="release-delivery-body">
          {error && <p className="error" role="alert">{error}</p>}
          {busy && <p className="muted" role="status">Working with the Git remote…</p>}
          {!delivery && !error && <p className="muted" role="status">Loading release delivery…</p>}
          {delivery && (
            <>
              <dl className="manifest-files">
                <dt>Review target</dt><dd className="code">{delivery.target_branch}</dd>
                {review && <><dt>Review branch</dt><dd className="code">{review.branch}</dd></>}
                {review?.published_at && <>
                  <dt>Published by</dt>
                  <dd>{review.publisher} · {new Date(review.published_at).toLocaleString()}</dd>
                </>}
                {promotion?.promoted_at && <>
                  <dt>Production tag</dt><dd className="code">{promotion.tag}</dd>
                  <dt>Tag SHA</dt><dd className="code">{promotion.tag_sha}</dd>
                  <dt>Reviewed Git tip</dt><dd className="code">{promotion.review_tip_sha}</dd>
                  <dt>Verification check</dt><dd className="code">{promotion.verification_id}</dd>
                  <dt>Promoted by</dt><dd>{promotion.promoter} · {new Date(promotion.promoted_at).toLocaleString()}</dd>
                </>}
              </dl>
              {!delivery.configured && <p className="muted">A Git review remote is required to publish or promote releases.</p>}
              {delivery.configured && (
                <div className="draft-actions">
                  {canPublish && !published && (
                    <button className="button secondary" disabled={busy} onClick={() => void change("review")}>
                      <GitPullRequest size={16} /> {review ? "Retry Review Publication" : "Publish Review Branch"}
                    </button>
                  )}
                  {published && !promotion?.promoted_at && review?.compare_url && (
                    <a className="button secondary release-compare" href={review.compare_url} target="_blank" rel="noreferrer">
                      <ExternalLink size={15} /> Compare on Git Host
                    </a>
                  )}
                  {canPromote && published && !promotion?.promoted_at && (
                    <button className="button primary" disabled={busy || !verified} onClick={() => void change("promote")}>
                      <Tag size={16} /> {promotion ? "Retry Production Promotion" : "Check Review and Promote"}
                    </button>
                  )}
                </div>
              )}
              {delivery.configured && canPromote && published && !verified && !promotion?.promoted_at && (
                <p className="muted">Promotion requires independent approval and a passing fixture check.</p>
              )}
              {promotion && !promotion.promoted_at && <p className="muted">Promotion was requested by {promotion.promoter}.</p>}
              {promotion?.promoted_at && <p className="status status-complete" role="status">Promoted to production</p>}
            </>
          )}
        </div>
      )}
    </details>
  );
}
