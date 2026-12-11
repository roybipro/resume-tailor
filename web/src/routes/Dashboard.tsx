import { Link } from "react-router-dom";

import {
  getMetrics,
  listApplications,
  listJobs,
  listProfiles,
  listTailored,
} from "../api/client";
import type { SuccessMetrics } from "../api/types";
import { APPLICATION_STATUSES, ErrorAlert, formatDate, STATUS_LABELS } from "../components/common";
import { useLoad } from "../components/useLoad";

function SectionError({ message, onRetry, what }: { message: string; onRetry: () => void; what: string }) {
  return (
    <>
      <ErrorAlert>{message}</ErrorAlert>
      <p>
        <button type="button" className="secondary" onClick={onRetry} aria-label={`Retry loading ${what}`}>
          Retry
        </button>
      </p>
    </>
  );
}

export default function Dashboard() {
  const profiles = useLoad(listProfiles);
  const jobs = useLoad(listJobs);
  const tailored = useLoad(listTailored);
  const applications = useLoad((signal) => listApplications(undefined, signal));
  const metrics = useLoad(getMetrics);

  const loading = profiles.loading || jobs.loading || tailored.loading || applications.loading;
  const jobById = new Map((jobs.data ?? []).map((j) => [j.id, j]));
  const apps = applications.data ?? [];
  const onlyProfile = (profiles.data ?? []).length === 1 ? profiles.data?.[0]?.id : undefined;
  const matchPath = (jobId: string) =>
    `/jobs/${encodeURIComponent(jobId)}/match${onlyProfile ? `?profile=${encodeURIComponent(onlyProfile)}` : ""}`;
  const noProfiles = !profiles.loading && !profiles.error && (profiles.data ?? []).length === 0;

  return (
    <div>
      <div className="page-head">
        <h1>Dashboard</h1>
        <Link to="/jobs/new" className="button">
          New job
        </Link>
      </div>
      <div role="status" className="live-status">
        {loading ? "Loading your data…" : ""}
      </div>

      {noProfiles && (
        <section className="card" aria-labelledby="empty-heading">
          <h2 id="empty-heading">Start with your resume</h2>
          <p>
            Upload your best resume so Resume Tailor can build a verified master profile. Every
            tailored bullet will trace back to it.
          </p>
          <Link to="/onboarding" className="button">
            Upload a resume
          </Link>
        </section>
      )}

      <section aria-labelledby="profiles-heading">
        <h2 id="profiles-heading">Profiles</h2>
        {profiles.error ? (
          <SectionError message={profiles.error} onRetry={profiles.reload} what="profiles" />
        ) : (profiles.data ?? []).length === 0 && !profiles.loading ? (
          <p>No profiles yet.</p>
        ) : (
          <ul className="plain-list">
            {(profiles.data ?? []).map((p) => (
              <li key={p.id}>
                <Link to={`/profiles/${p.id}`}>{p.name}</Link>{" "}
                <span className="muted">
                  version {p.current_version_number ?? "–"} · updated {formatDate(p.updated_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="jobs-heading">
        <h2 id="jobs-heading">Recent jobs</h2>
        {jobs.error ? (
          <SectionError message={jobs.error} onRetry={jobs.reload} what="jobs" />
        ) : (jobs.data ?? []).length === 0 && !jobs.loading ? (
          <p>No jobs yet. Paste a job description to get started.</p>
        ) : (
          <ul className="plain-list">
            {(jobs.data ?? []).slice(0, 10).map((j) => (
              <li key={j.id}>
                <Link to={matchPath(j.id)}>
                  {j.title || "Untitled role"}
                  {j.company ? ` at ${j.company}` : ""}
                </Link>{" "}
                <span className="muted">{formatDate(j.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="tailored-heading">
        <h2 id="tailored-heading">Recent tailored resumes</h2>
        {tailored.error ? (
          <SectionError message={tailored.error} onRetry={tailored.reload} what="tailored resumes" />
        ) : (tailored.data ?? []).length === 0 && !tailored.loading ? (
          <p>Nothing tailored yet.</p>
        ) : (
          <ul className="plain-list">
            {(tailored.data ?? []).slice(0, 10).map((t) => {
              const job = jobById.get(t.job_id);
              const label = job
                ? `${job.title || "Untitled role"}${job.company ? ` at ${job.company}` : ""}`
                : "Tailored resume";
              return (
                <li key={t.id}>
                  <Link to={`/tailored/${t.id}`}>{label}</Link>{" "}
                  <span className="muted">{formatDate(t.created_at)}</span>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section aria-labelledby="applications-heading">
        <h2 id="applications-heading">Applications</h2>
        {applications.error ? (
          <SectionError
            message={applications.error}
            onRetry={applications.reload}
            what="applications"
          />
        ) : apps.length === 0 && !applications.loading ? (
          <p>No applications logged yet.</p>
        ) : (
          <>
            <ul className="plain-list" aria-label="Applications by status">
              {APPLICATION_STATUSES.map((s) => (
                <li key={s}>
                  {STATUS_LABELS[s]}: {apps.filter((a) => a.status === s).length}
                </li>
              ))}
            </ul>
            <ul className="plain-list">
              {apps.slice(0, 5).map((a) => (
                <li key={a.id}>
                  <Link to={`/applications/${encodeURIComponent(a.id)}`}>
                    {a.job_title || "Untitled role"}
                    {a.job_company ? ` at ${a.job_company}` : ""}
                  </Link>{" "}
                  <span className="muted">{STATUS_LABELS[a.status]}</span>
                </li>
              ))}
            </ul>
            <p>
              <Link to="/applications">All applications</Link>
            </p>
          </>
        )}
      </section>

      <section aria-labelledby="metrics-heading">
        <h2 id="metrics-heading">How tailoring is going</h2>
        {metrics.error ? (
          <SectionError message={metrics.error} onRetry={metrics.reload} what="metrics" />
        ) : metrics.data ? (
          <MetricsList metrics={metrics.data} />
        ) : null}
      </section>
    </div>
  );
}

function percent(rate: number): string {
  return `${Math.round(rate * 100)}%`;
}

function MetricsList({ metrics }: { metrics: SuccessMetrics }) {
  const { edits, callbacks } = metrics;
  return (
    <ul className="plain-list" aria-label="Success metrics">
      <li>
        Edits per tailored resume:{" "}
        {edits.avg_edits_per_resume === null ? (
          "no tailored resumes yet"
        ) : (
          <>
            {edits.avg_edits_per_resume.toFixed(1)} on average{" "}
            <span className="muted">
              ({edits.total_edits} edits on {edits.tailored_resumes} resumes; goal: under{" "}
              {edits.target_avg_below})
            </span>
          </>
        )}
      </li>
      <li>
        Callback rate:{" "}
        {callbacks.callback_rate === null ? (
          "no applications sent yet"
        ) : (
          <>
            {percent(callbacks.callback_rate)}{" "}
            <span className="muted">
              ({callbacks.callbacks} of {callbacks.applications_sent} sent applications)
            </span>
          </>
        )}
      </li>
    </ul>
  );
}
