import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import {
  ApiError,
  deleteApplication,
  getApplication,
  updateApplication,
} from "../api/client";
import type { ApplicationDetail as Detail, ApplicationStatus } from "../api/types";
import { NOTES_MAX, StatusSelect } from "../components/ApplicationForm";
import {
  ErrorAlert,
  formatDate,
  fromDateInput,
  STATUS_LABELS,
  toDateInput,
} from "../components/common";
import { useLoad } from "../components/useLoad";

export default function ApplicationDetail() {
  const { id = "" } = useParams();
  return <DetailView key={id} id={id} />;
}

function DetailView({ id }: { id: string }) {
  const { data, error, loading } = useLoad(() => getApplication(id));
  return (
    <div>
      <h1>Application</h1>
      <p>
        <Link to="/applications">Back to applications</Link>
      </p>
      <div role="status" className="live-status">
        {loading ? "Loading application…" : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {data && <Editor initial={data} />}
    </div>
  );
}

function Editor({ initial }: { initial: Detail }) {
  const navigate = useNavigate();
  const [app, setApp] = useState(initial);
  const [status, setStatus] = useState<ApplicationStatus>(initial.status);
  const [date, setDate] = useState(toDateInput(initial.applied_at));
  const [notes, setNotes] = useState(initial.notes);
  const [callback, setCallback] = useState(initial.callback);
  // Interviewing and offer can only follow a callback; the server enforces the same rule.
  const impliesCallback = status === "interviewing" || status === "offer";
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const resume = app.resume;
  const errorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setSaved(false);
    setError(null);
    try {
      const updated = await updateApplication(app.id, {
        status,
        applied_at: fromDateInput(date),
        callback: callback || impliesCallback,
        notes,
      });
      setApp(updated);
      setCallback(updated.callback);
      setSaved(true);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the application.");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm("Delete this application? The tailored resume is kept.")) return;
    setBusy(true);
    setError(null);
    try {
      await deleteApplication(app.id);
      navigate("/applications");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not delete the application.");
      setBusy(false);
    }
  }

  return (
    <>
      <section aria-labelledby="app-summary-heading" className="card">
        <h2 id="app-summary-heading">
          {app.job_title || "Untitled role"}
          {app.job_company ? ` at ${app.job_company}` : ""}
        </h2>
        <p className="muted">
          {STATUS_LABELS[app.status]}
          {app.callback ? " · got a callback" : ""} · logged {formatDate(app.created_at)}
        </p>
        {app.tailored_resume_id ? (
          <p>
            Resume sent: profile version {app.profile_version_number ?? "–"} ·{" "}
            <Link to={`/tailored/${encodeURIComponent(app.tailored_resume_id)}`}>
              Open tailored resume
            </Link>{" "}
            ·{" "}
            <a href={`/api/tailored/${encodeURIComponent(app.tailored_resume_id)}/pdf`}>
              Download PDF
            </a>
          </p>
        ) : (
          <p>The tailored resume for this application is no longer available.</p>
        )}
      </section>

      <section aria-labelledby="app-edit-heading">
        <h2 id="app-edit-heading">Update</h2>
        <form onSubmit={save}>
          <div className="field-row">
            <div className="field">
              <label htmlFor="app-status">Status</label>
              <StatusSelect id="app-status" value={status} onChange={(v) => {
                  setStatus(v);
                  setSaved(false);
                }} />
            </div>
            <div className="field">
              <label htmlFor="app-date">Date applied</label>
              <input
                id="app-date"
                type="date"
                value={date}
                onChange={(e) => {
                  setDate(e.target.value);
                  setSaved(false);
                }}
              />
            </div>
          </div>
          <div className="field">
            <label className="check">
              <input
                type="checkbox"
                checked={callback || impliesCallback}
                disabled={impliesCallback}
                aria-describedby="app-callback-help"
                onChange={(e) => {
                  setCallback(e.target.checked);
                  setSaved(false);
                }}
              />{" "}
              Got a callback (screen or interview)
            </label>
            <p id="app-callback-help" className="muted">
              Counts toward your callback rate on the dashboard, even if the application is later
              rejected.
            </p>
          </div>
          <div className="field">
            <label htmlFor="app-notes">Notes</label>
            <textarea
              id="app-notes"
              rows={5}
              maxLength={NOTES_MAX}
              value={notes}
              onChange={(e) => {
                setNotes(e.target.value);
                setSaved(false);
              }}
            />
          </div>
          <div role="status" className="live-status">
            {saved ? "Application saved." : ""}
          </div>
          {error && <ErrorAlert alertRef={errorRef}>{error}</ErrorAlert>}
          <p>
            <button type="submit" disabled={busy}>
              Save changes
            </button>{" "}
            <button type="button" className="secondary" disabled={busy} onClick={remove}>
              Delete application
            </button>
          </p>
        </form>
      </section>

      {resume && (
        <section aria-labelledby="app-resume-heading" className="resume">
          <h2 id="app-resume-heading">Resume as sent</h2>
          <p className="muted">
            This is the exact version stored when you tailored it. It never changes, even if you
            edit your profile later.
          </p>
          <h3>{resume.basics.name || "Your resume"}</h3>
          {resume.summary && <p>{resume.summary.text}</p>}
          {(resume.sections ?? []).map((section) => (
            <section key={section.kind} aria-labelledby={`sent-${section.kind}`}>
              <h3 id={`sent-${section.kind}`}>{section.title}</h3>
              {(section.entries ?? []).map((entry) => (
                <article key={entry.source_entry_id} className="entry">
                  <h4>
                    {entry.title}
                    {entry.subtitle ? `, ${entry.subtitle}` : ""}
                  </h4>
                  {(entry.bullets ?? []).length > 0 && (
                    <ul className="bullets">
                      {entry.bullets?.map((b) => (
                        <li key={b.source_bullet_id}>{b.text}</li>
                      ))}
                    </ul>
                  )}
                </article>
              ))}
            </section>
          ))}
        </section>
      )}
    </>
  );
}
