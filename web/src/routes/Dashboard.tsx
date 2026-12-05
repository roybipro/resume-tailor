import { Link } from "react-router-dom";

import { listApplications, listJobs, listProfiles, listTailored } from "../api/client";
import { APPLICATION_STATUSES, ErrorAlert, formatDate, STATUS_LABELS } from "../components/common";
import { useLoad } from "../components/useLoad";

export default function Dashboard() {
  const profiles = useLoad(listProfiles);
  const jobs = useLoad(listJobs);
  const tailored = useLoad(listTailored);
  const applications = useLoad(() => listApplications());

  const loading = profiles.loading || jobs.loading || tailored.loading || applications.loading;
  const error = profiles.error ?? jobs.error ?? tailored.error ?? applications.error;
  const jobById = new Map((jobs.data ?? []).map((j) => [j.id, j]));
  const apps = applications.data ?? [];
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
      {error && <ErrorAlert>{error}</ErrorAlert>}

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
        {(profiles.data ?? []).length === 0 && !loading ? (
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
        {(jobs.data ?? []).length === 0 && !loading ? (
          <p>No jobs yet. Paste a job description to get started.</p>
        ) : (
          <ul className="plain-list">
            {(jobs.data ?? []).slice(0, 10).map((j) => (
              <li key={j.id}>
                <strong>{j.title || "Untitled role"}</strong>
                {j.company ? ` at ${j.company}` : ""}{" "}
                <span className="muted">{formatDate(j.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="tailored-heading">
        <h2 id="tailored-heading">Recent tailored resumes</h2>
        {(tailored.data ?? []).length === 0 && !loading ? (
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
        {apps.length === 0 && !loading ? (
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
    </div>
  );
}
