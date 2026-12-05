import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError, getDiff, postDecisions } from "../api/client";
import type { DecisionValue, DiffItem, DiffOp, DiffOut } from "../api/types";
import { ErrorAlert, LiveStatus } from "../components/common";
import { useLoad } from "../components/useLoad";

const STATUS_LABEL: Record<DiffItem["status"], string> = {
  unchanged: "Unchanged",
  rephrased: "Rephrased",
  reverted: "Reverted to original",
  flagged: "Flagged for review",
};
const STATUS_ICON: Record<DiffItem["status"], string> = {
  unchanged: "=",
  rephrased: "✎",
  reverted: "↺",
  flagged: "⚠",
};

/** One side of the diff: `equal` plus either removed (original side) or added (tailored side). */
function DiffText({ ops, side }: { ops: DiffOp[]; side: "original" | "tailored" }) {
  return (
    <p>
      {ops.map((op, i) => {
        if (op.op === "equal") return <span key={i}>{op.text}</span>;
        if (op.op === "delete" && side === "original")
          return (
            <del key={i} className="diff-del">
              <span className="visually-hidden">removed: </span>
              {op.text}
            </del>
          );
        if (op.op === "insert" && side === "tailored")
          return (
            <ins key={i} className="diff-ins">
              <span className="visually-hidden">added: </span>
              {op.text}
            </ins>
          );
        return null;
      })}
    </p>
  );
}

function isChanged(item: DiffItem): boolean {
  return item.status === "rephrased" || item.status === "flagged";
}

function exportNote(item: DiffItem): string {
  if (!isChanged(item)) return "";
  const usesTailored = item.effective_text === item.tailored_text;
  return usesTailored
    ? "The export will use the tailored text."
    : "The export will use your original text.";
}

function ReviewItem({
  item,
  label,
  onDecide,
}: {
  item: DiffItem;
  label: string;
  onDecide: (id: string, decision: DecisionValue) => void;
}) {
  const changed = isChanged(item);
  const flagged = item.status === "flagged";
  return (
    <li className={`review-item${flagged ? " is-flagged" : ""}`}>
      <p className="bullet-meta">
        <strong>{label}</strong>
        <span className="muted">Source: {item.source_bullet_id}</span>
        <span className={`badge badge-${item.status}`}>
          <span aria-hidden="true">{STATUS_ICON[item.status]} </span>
          {STATUS_LABEL[item.status]}
        </span>
      </p>
      {changed ? (
        <div className="review-columns">
          <div>
            <div className="col-label">Original</div>
            <DiffText ops={item.ops} side="original" />
          </div>
          <div>
            <div className="col-label">Tailored</div>
            <DiffText ops={item.ops} side="tailored" />
          </div>
        </div>
      ) : (
        <p>{item.effective_text ?? item.original_text}</p>
      )}
      {flagged && (
        <p className="review-flag">
          <span aria-hidden="true">⚠ </span>
          Flagged: {item.flags.length ? item.flags.join("; ") : "could not be verified"}
        </p>
      )}
      {item.status === "reverted" && (
        <p className="review-note">
          The rewrite could not be verified, so your original text is used.
        </p>
      )}
      {changed && (
        <>
          <p className="review-note">{exportNote(item)}</p>
          <div className="review-actions">
            <button
              type="button"
              className="secondary"
              aria-pressed={item.decision === "accept"}
              aria-label={`${flagged ? "Accept flagged text" : "Accept change"} for ${item.bullet_id}`}
              onClick={() => onDecide(item.bullet_id, "accept")}
            >
              Accept
            </button>
            <button
              type="button"
              className="secondary"
              aria-pressed={item.decision === "reject"}
              aria-label={`Reject change for ${item.bullet_id}`}
              onClick={() => onDecide(item.bullet_id, "reject")}
            >
              Reject
            </button>
          </div>
        </>
      )}
    </li>
  );
}

export default function TailorReview() {
  const { id = "" } = useParams();
  return <ReviewView key={id} id={id} />;
}

function allItems(diff: DiffOut): DiffItem[] {
  const items: DiffItem[] = diff.summary ? [diff.summary] : [];
  for (const s of diff.sections)
    for (const e of s.entries) for (const b of e.bullets) items.push(b);
  return items;
}

function ReviewView({ id }: { id: string }) {
  const navigate = useNavigate();
  const { data, error, loading } = useLoad(() => getDiff(id));
  const [latest, setLatest] = useState<DiffOut | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const diff = latest ?? data;

  async function save(targets: { target_id: string; decision: DecisionValue }[]) {
    if (targets.length === 0) {
      setStatus("Nothing to change.");
      return;
    }
    setSaveError(null);
    const only = targets.length === 1 ? targets[0] : undefined;
    try {
      const updated = await postDecisions(id, targets);
      setLatest(updated);
      setStatus(
        only
          ? `Saved: ${only.decision === "accept" ? "accepted" : "rejected"} ${only.target_id}.`
          : `Saved ${targets.length} decisions.`,
      );
    } catch (err) {
      setSaveError(
        err instanceof ApiError ? `Could not save: ${err.message}` : "Could not save your decision.",
      );
      setStatus("");
    }
  }

  function decideOne(targetId: string, decision: DecisionValue) {
    const current = diff && allItems(diff).find((i) => i.bullet_id === targetId);
    if (current?.decision === decision) return;
    void save([{ target_id: targetId, decision }]);
  }

  function decideMany(decision: DecisionValue, pick: (i: DiffItem) => boolean) {
    if (!diff) return;
    const targets = allItems(diff)
      .filter((i) => pick(i) && i.decision !== decision)
      .map((i) => ({ target_id: i.bullet_id, decision }));
    void save(targets);
  }

  return (
    <div>
      <h1>Review tailored changes</h1>
      <p>
        <Link to={`/tailored/${encodeURIComponent(id)}`}>Back to the tailored resume</Link>
      </p>
      <LiveStatus>{loading ? "Loading changes…" : status}</LiveStatus>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {saveError && <ErrorAlert>{saveError}</ErrorAlert>}

      {diff && (
        <>
          <section aria-labelledby="review-summary-heading" className="card">
            <h2 id="review-summary-heading">Summary of changes</h2>
            <ul className="plain-list">
              <li>Rephrased: {diff.counts.rephrased}</li>
              <li>Flagged (not exported unless accepted): {diff.counts.flagged}</li>
              <li>Unchanged: {diff.counts.unchanged}</li>
              <li>Reverted to original: {diff.counts.reverted}</li>
              <li>
                Accepted: {diff.counts.accepted} · Rejected: {diff.counts.rejected} · Not yet
                decided: {diff.counts.undecided}
              </li>
            </ul>
            <div className="button-row" role="group" aria-label="Bulk actions">
              <button
                type="button"
                className="secondary"
                onClick={() => decideMany("accept", (i) => i.status === "rephrased")}
              >
                Accept all safe changes
              </button>
              <button
                type="button"
                className="secondary"
                onClick={() => decideMany("reject", isChanged)}
              >
                Reject all
              </button>
              <button type="button" onClick={() => navigate(`/tailored/${encodeURIComponent(id)}`)}>
                Continue to export
              </button>
            </div>
          </section>

          {diff.summary && (
            <section aria-labelledby="review-summary-item">
              <h2 id="review-summary-item">Summary</h2>
              <ul className="review-list">
                <ReviewItem item={diff.summary} label="Summary" onDecide={decideOne} />
              </ul>
            </section>
          )}

          {diff.sections.map((section) => (
            <section key={section.kind} aria-labelledby={`review-${section.kind}`}>
              <h2 id={`review-${section.kind}`}>{section.title}</h2>
              {section.entries
                .filter((e) => e.bullets.length > 0)
                .map((entry) => (
                  <article key={entry.source_entry_id}>
                    <h3>
                      {entry.title}
                      {entry.subtitle ? `, ${entry.subtitle}` : ""}
                    </h3>
                    <ul className="review-list">
                      {entry.bullets.map((b) => (
                        <ReviewItem
                          key={b.bullet_id}
                          item={b}
                          label={`Bullet ${b.bullet_id}`}
                          onDecide={decideOne}
                        />
                      ))}
                    </ul>
                  </article>
                ))}
            </section>
          ))}
        </>
      )}
    </div>
  );
}
