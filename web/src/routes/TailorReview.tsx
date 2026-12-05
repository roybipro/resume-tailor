import { useEffect, useRef, useState } from "react";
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
  actionName,
  busy,
  onDecide,
}: {
  item: DiffItem;
  label: string;
  actionName: string;
  busy: boolean;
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
              aria-disabled={busy}
              aria-label={`${flagged ? "Accept flagged text" : "Accept change"}: ${actionName}`}
              onClick={() => onDecide(item.bullet_id, "accept")}
            >
              Accept
            </button>
            <button
              type="button"
              className="secondary"
              aria-pressed={item.decision === "reject"}
              aria-disabled={busy}
              aria-label={`Reject change: ${actionName}`}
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

/** Short, unique accessible snippets (first ~6 words) for each changed bullet. */
function actionNames(diff: DiffOut): Map<string, string> {
  const changed = allItems(diff).filter(isChanged);
  const snippets = changed.map((i) => {
    const words = i.original_text.trim().split(/\s+/).filter(Boolean);
    const head = words.slice(0, 6).join(" ");
    return words.length > 6 ? `${head}…` : head || i.bullet_id;
  });
  const counts = new Map<string, number>();
  for (const sn of snippets) counts.set(sn, (counts.get(sn) ?? 0) + 1);
  const names = new Map<string, string>();
  changed.forEach((i, idx) => {
    const sn = snippets[idx]!;
    names.set(i.bullet_id, (counts.get(sn) ?? 0) > 1 ? `${sn} (item ${idx + 1})` : sn);
  });
  return names;
}

function ReviewView({ id }: { id: string }) {
  const navigate = useNavigate();
  const { data, error, loading } = useLoad(() => getDiff(id));
  const [latest, setLatest] = useState<DiffOut | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [saving, setSaving] = useState(false);
  const diff = latest ?? data;
  const diffRef = useRef<DiffOut | null | undefined>(null);
  const savingRef = useRef(false);
  const seqRef = useRef(0);
  useEffect(() => {
    diffRef.current = diff;
  }, [diff]);

  async function save(targets: { target_id: string; decision: DecisionValue }[]) {
    if (savingRef.current) return;
    if (targets.length === 0) {
      setStatus("Nothing to change.");
      return;
    }
    savingRef.current = true;
    setSaving(true);
    setSaveError(null);
    const seq = ++seqRef.current;
    const only = targets.length === 1 ? targets[0] : undefined;
    try {
      const updated = await postDecisions(id, targets);
      if (seq !== seqRef.current) return;
      diffRef.current = updated;
      setLatest(updated);
      setStatus(
        only
          ? `Saved: ${only.decision === "accept" ? "accepted" : "rejected"} ${only.target_id}.`
          : `Saved ${targets.length} decisions.`,
      );
    } catch (err) {
      if (seq !== seqRef.current) return;
      setSaveError(
        err instanceof ApiError ? `Could not save: ${err.message}` : "Could not save your decision.",
      );
      setStatus("");
    } finally {
      if (seq === seqRef.current) {
        savingRef.current = false;
        setSaving(false);
      }
    }
  }

  function decideOne(targetId: string, decision: DecisionValue) {
    if (savingRef.current) return;
    const cur = diffRef.current;
    const current = cur && allItems(cur).find((i) => i.bullet_id === targetId);
    if (current?.decision === decision) return;
    void save([{ target_id: targetId, decision }]);
  }

  function decideMany(decision: DecisionValue, pick: (i: DiffItem) => boolean) {
    const cur = diffRef.current;
    if (savingRef.current || !cur) return;
    const targets = allItems(cur)
      .filter((i) => pick(i) && i.decision !== decision)
      .map((i) => ({ target_id: i.bullet_id, decision }));
    void save(targets);
  }

  const names = diff ? actionNames(diff) : new Map<string, string>();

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
                aria-disabled={saving}
                onClick={() => decideMany("accept", (i) => i.status === "rephrased")}
              >
                Accept all safe changes
              </button>
              <button
                type="button"
                className="secondary"
                aria-disabled={saving}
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
                <ReviewItem item={diff.summary} label="Summary"
                  actionName={names.get(diff.summary.bullet_id) ?? ""}
                  busy={saving}
                  onDecide={decideOne} />
              </ul>
            </section>
          )}

          {diff.sections.map((section, si) => (
            <section key={`${si}-${section.kind}`} aria-labelledby={`review-section-${si}`}>
              <h2 id={`review-section-${si}`}>{section.title}</h2>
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
                          actionName={names.get(b.bullet_id) ?? ""}
                          busy={saving}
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
