import { useState } from "react";
import { Link } from "react-router-dom";

import { ApiError, createApplication } from "../api/client";
import type { ApplicationStatus } from "../api/types";
import {
  APPLICATION_STATUSES,
  ErrorAlert,
  fromDateInput,
  STATUS_LABELS,
} from "./common";

export const NOTES_MAX = 5000;

export function StatusSelect({
  id,
  value,
  onChange,
}: {
  id: string;
  value: ApplicationStatus;
  onChange: (s: ApplicationStatus) => void;
}) {
  return (
    <select
      id={id}
      value={value}
      onChange={(e) => onChange(e.target.value as ApplicationStatus)}
    >
      {APPLICATION_STATUSES.map((s) => (
        <option key={s} value={s}>
          {STATUS_LABELS[s]}
        </option>
      ))}
    </select>
  );
}

/** "Log as application" on the tailored resume screen (FR-14). */
export default function LogApplication({ tailoredId }: { tailoredId: string }) {
  const [status, setStatus] = useState<ApplicationStatus>("applied");
  const [date, setDate] = useState("");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [createdId, setCreatedId] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await createApplication({
        tailored_resume_id: tailoredId,
        status,
        applied_at: fromDateInput(date),
        notes,
      });
      setCreatedId(created.id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not log the application.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="log-app-heading" className="card">
      <h2 id="log-app-heading">Log as application</h2>
      <div role="status" className="live-status">
        {createdId ? "Application logged." : ""}
      </div>
      {createdId ? (
        <p>
          <Link to={`/applications/${encodeURIComponent(createdId)}`}>View the application</Link>
        </p>
      ) : (
        <form onSubmit={submit}>
          <div className="field-row">
            <div className="field">
              <label htmlFor="log-status">Status</label>
              <StatusSelect id="log-status" value={status} onChange={setStatus} />
            </div>
            <div className="field">
              <label htmlFor="log-date">Date applied</label>
              <input
                id="log-date"
                type="date"
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </div>
          </div>
          <div className="field">
            <label htmlFor="log-notes">Notes</label>
            <textarea
              id="log-notes"
              rows={3}
              maxLength={NOTES_MAX}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </div>
          {error && <ErrorAlert>{error}</ErrorAlert>}
          <button type="submit" disabled={busy}>
            {busy ? "Logging…" : "Log application"}
          </button>
        </form>
      )}
    </section>
  );
}
