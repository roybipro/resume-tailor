import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { ApiError, getDiff, postDecisions, putBulletEdit, revertBulletEdit } from "../api/client";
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
/** Same limit as the backend (`BulletEditIn.text`). */
const EDIT_MAX = 1000;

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
  return !item.edited && (item.status === "rephrased" || item.status === "flagged");
}

function normalizeText(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function exportNote(item: DiffItem): string {
  if (!isChanged(item)) return "";
  const usesTailored = item.effective_text === item.tailored_text;
  return usesTailored
    ? "The export will use the tailored text."
    : "The export will use your original text.";
}

type SaveEdit = (id: string, text: string) => Promise<boolean>;
type RevertEdit = (id: string) => Promise<boolean>;

/** Inline editor for one bullet: labelled textarea, Save / Cancel, Escape cancels. */
function BulletEditor({
  item,
  actionName,
  busy,
  onSave,
  onClose,
}: {
  item: DiffItem;
  actionName: string;
  busy: boolean;
  onSave: SaveEdit;
  onClose: (message?: string) => void;
}) {
  // Bullet IDs are unique and URL-safe (`[A-Za-z0-9_-]`), so they make valid element IDs.
  const uid = `bullet-edit-${item.bullet_id}`;
  const fieldId = `${uid}-text`;
  const hintId = `${uid}-hint`;
  const errorId = `${uid}-error`;
  const current = item.edited_text ?? item.effective_text ?? item.tailored_text;
  const [draft, setDraft] = useState(current);
  const [invalid, setInvalid] = useState<string | null>(null);
  const fieldRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    fieldRef.current?.focus();
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    const text = normalizeText(draft);
    if (!text) {
      setInvalid("Enter the text for this bullet, or cancel.");
      fieldRef.current?.focus();
      return;
    }
    setInvalid(null);
    if (text === normalizeText(current)) {
      onClose("No changes to save.");
      return;
    }
    if (await onSave(item.bullet_id, text)) onClose();
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose("Edit cancelled.");
    }
  }

  return (
    <form className="bullet-editor" onSubmit={submit} noValidate>
      <div className="field">
        <label htmlFor={fieldId}>
          Your text{" "}<span className="visually-hidden">for: {actionName}</span>
        </label>
        <p id={hintId} className="review-note">
          Numbers and skills are checked against your original bullet. Press Escape to cancel.
        </p>
        <textarea
          id={fieldId}
          ref={fieldRef}
          rows={3}
          maxLength={EDIT_MAX}
          value={draft}
          aria-invalid={invalid ? true : undefined}
          aria-describedby={invalid ? `${hintId} ${errorId}` : hintId}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
        />
        {invalid && (
          <p id={errorId} className="review-flag">
            <span aria-hidden="true">✖ </span>
            {invalid}
          </p>
        )}
      </div>
      <div className="review-actions">
        <button type="submit" aria-disabled={busy}>
          Save{" "}<span className="visually-hidden">your text: {actionName}</span>
        </button>
        <button type="button" className="secondary" onClick={() => onClose("Edit cancelled.")}>
          Cancel{" "}<span className="visually-hidden">editing: {actionName}</span>
        </button>
      </div>
    </form>
  );
}

function ReviewItem({
  item,
  label,
  actionName,
  busy,
  onDecide,
  onSaveEdit,
  onRevertEdit,
  onStatus,
}: {
  item: DiffItem;
  label: string;
  actionName: string;
  busy: boolean;
  onDecide: (id: string, decision: DecisionValue) => void;
  /** Bullets only; the summary cannot be edited. */
  onSaveEdit?: SaveEdit;
  onRevertEdit?: RevertEdit;
  onStatus: (message: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const editButtonRef = useRef<HTMLButtonElement>(null);
  const changed = isChanged(item);
  const edited = item.edited === true;
  const warnings = item.edit_warnings ?? [];
  const flagged = edited ? warnings.length > 0 : item.status === "flagged";

  function closeEditor(message?: string) {
    setEditing(false);
    if (message) onStatus(message);
    // The edit button re-mounts after the editor closes; focus it on the next frame.
    requestAnimationFrame(() => editButtonRef.current?.focus());
  }

  async function revert() {
    if (busy || !onRevertEdit) return;
    if (await onRevertEdit(item.bullet_id)) editButtonRef.current?.focus();
  }

  return (
    <li className={`review-item${flagged ? " is-flagged" : ""}`}>
      <p className="bullet-meta">
        <strong>{label}</strong>
        <span className="muted">Source: {item.source_bullet_id}</span>
        {edited ? (
          <span className={`badge ${warnings.length ? "badge-flagged" : "badge-rephrased"}`}>
            <span aria-hidden="true">{warnings.length ? "⚠" : "✎"} </span>
            Edited by you
          </span>
        ) : (
          <span className={`badge badge-${item.status}`}>
            <span aria-hidden="true">{STATUS_ICON[item.status]} </span>
            {STATUS_LABEL[item.status]}
          </span>
        )}
      </p>
      {edited ? (
        <div className="review-columns">
          <div>
            <div className="col-label">Original</div>
            <DiffText ops={item.ops} side="original" />
          </div>
          <div>
            <div className="col-label">Your text</div>
            <DiffText ops={item.ops} side="tailored" />
          </div>
        </div>
      ) : changed ? (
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
      {edited && warnings.length > 0 && (
        <p className="review-flag">
          <span aria-hidden="true">⚠ </span>
          Not backed by your original bullet: {warnings.join("; ")}
        </p>
      )}
      {edited && (
        <p className="review-note">
          {warnings.length
            ? "Your text is exported as written. Check these details before you send the resume."
            : "Your text is exported. Its numbers and skills match your original bullet."}
        </p>
      )}
      {!edited && item.status === "flagged" && (
        <p className="review-flag">
          <span aria-hidden="true">⚠ </span>
          Flagged: {item.flags.length ? item.flags.join("; ") : "could not be verified"}
        </p>
      )}
      {!edited && item.status === "reverted" && (
        <p className="review-note">
          The rewrite could not be verified, so your original text is used.
        </p>
      )}
      {changed && <p className="review-note">{exportNote(item)}</p>}
      {editing && onSaveEdit ? (
        <BulletEditor
          item={item}
          actionName={actionName}
          busy={busy}
          onSave={onSaveEdit}
          onClose={closeEditor}
        />
      ) : (
        (changed || onSaveEdit) && (
          <div className="review-actions">
            {changed && (
              <>
                <button
                  type="button"
                  className="secondary"
                  aria-pressed={item.decision === "accept"}
                  aria-disabled={busy}
                  aria-label={`${item.status === "flagged" ? "Accept flagged text" : "Accept change"}: ${actionName}`}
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
              </>
            )}
            {onSaveEdit && (
              <button
                type="button"
                className="secondary"
                ref={editButtonRef}
                aria-label={`Edit text: ${actionName}`}
                onClick={() => setEditing(true)}
              >
                Edit text
              </button>
            )}
            {edited && onRevertEdit && (
              <button
                type="button"
                className="secondary"
                aria-disabled={busy}
                aria-label={`Revert to generated text: ${actionName}`}
                onClick={() => void revert()}
              >
                Revert to generated text
              </button>
            )}
          </div>
        )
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

/** Short, unique accessible snippets (first ~6 words of the original) for each item. */
function actionNames(diff: DiffOut): Map<string, string> {
  const items = allItems(diff);
  const snippets = items.map((i) => {
    const words = i.original_text.trim().split(/\s+/).filter(Boolean);
    const head = words.slice(0, 6).join(" ");
    return words.length > 6 ? `${head}…` : head || i.bullet_id;
  });
  const counts = new Map<string, number>();
  for (const sn of snippets) counts.set(sn, (counts.get(sn) ?? 0) + 1);
  const names = new Map<string, string>();
  items.forEach((i, idx) => {
    const sn = snippets[idx]!;
    names.set(i.bullet_id, (counts.get(sn) ?? 0) > 1 ? `${sn} (item ${idx + 1})` : sn);
  });
  return names;
}

function findItem(diff: DiffOut, id: string): DiffItem | undefined {
  return allItems(diff).find((i) => i.bullet_id === id);
}

function editSavedMessage(diff: DiffOut, id: string): string {
  const item = findItem(diff, id);
  if (!item?.edited) return `Your text matches the generated text, so ${id} uses it.`;
  const warnings = item.edit_warnings ?? [];
  return warnings.length
    ? `Saved your text for ${id}. Warning: ${warnings.join("; ")}.`
    : `Saved your text for ${id}. Numbers and skills match your original bullet.`;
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

  /** Run one write at a time; returns whether it succeeded and was applied. */
  async function run(
    request: () => Promise<DiffOut>,
    message: (updated: DiffOut) => string,
    failure: string,
  ): Promise<boolean> {
    if (savingRef.current) return false;
    savingRef.current = true;
    setSaving(true);
    setSaveError(null);
    const seq = ++seqRef.current;
    try {
      const updated = await request();
      if (seq !== seqRef.current) return false;
      diffRef.current = updated;
      setLatest(updated);
      setStatus(message(updated));
      return true;
    } catch (err) {
      if (seq !== seqRef.current) return false;
      setSaveError(err instanceof ApiError ? `Could not save: ${err.message}` : failure);
      setStatus("");
      return false;
    } finally {
      if (seq === seqRef.current) {
        savingRef.current = false;
        setSaving(false);
      }
    }
  }

  async function save(targets: { target_id: string; decision: DecisionValue }[]) {
    if (savingRef.current) return;
    if (targets.length === 0) {
      setStatus("Nothing to change.");
      return;
    }
    const only = targets.length === 1 ? targets[0] : undefined;
    await run(
      () => postDecisions(id, targets),
      () =>
        only
          ? `Saved: ${only.decision === "accept" ? "accepted" : "rejected"} ${only.target_id}.`
          : `Saved ${targets.length} decisions.`,
      "Could not save your decision.",
    );
  }

  function decideOne(targetId: string, decision: DecisionValue) {
    if (savingRef.current) return;
    const cur = diffRef.current;
    const current = cur && findItem(cur, targetId);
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

  const saveEdit: SaveEdit = (bulletId, text) =>
    run(
      () => putBulletEdit(id, bulletId, text),
      (updated) => editSavedMessage(updated, bulletId),
      "Could not save your text.",
    );

  const revertEdit: RevertEdit = (bulletId) =>
    run(
      () => revertBulletEdit(id, bulletId),
      () => `Reverted ${bulletId} to the generated text.`,
      "Could not revert your text.",
    );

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
              <li>
                Edited by you: {diff.counts.edited ?? 0} (with warnings:{" "}
                {diff.counts.edit_warnings ?? 0}) · Edits saved: {diff.edit_count ?? 0}
              </li>
            </ul>
            <div className="button-row" role="group" aria-label="Bulk actions">
              <button
                type="button"
                className="secondary"
                aria-disabled={saving}
                onClick={() => decideMany("accept", (i) => isChanged(i) && i.status === "rephrased")}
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
                  onDecide={decideOne}
                  onStatus={setStatus} />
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
                          onSaveEdit={saveEdit}
                          onRevertEdit={revertEdit}
                          onStatus={setStatus}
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
