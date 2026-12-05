import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError, listApplications } from "../api/client";
import type { ApplicationOut, ApplicationStatus } from "../api/types";
import {
  APPLICATION_STATUSES,
  ErrorAlert,
  formatDay,
  STATUS_LABELS,
} from "../components/common";

export default function Applications() {
  const [filter, setFilter] = useState<ApplicationStatus | "">("");
  const [rows, setRows] = useState<ApplicationOut[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    listApplications(filter || undefined).then(
      (data) => {
        if (!active) return;
        setRows(data);
        setError(null);
      },
      (err: unknown) => {
        if (!active) return;
        setRows([]);
        setError(err instanceof ApiError ? err.message : "Something went wrong.");
      },
    );
    return () => {
      active = false;
    };
  }, [filter]);

  const loading = rows === null;

  return (
    <div>
      <h1>Applications</h1>
      <div className="field">
        <label htmlFor="status-filter">Filter by status</label>
        <select
          id="status-filter"
          value={filter}
          onChange={(e) => {
            setRows(null);
            setFilter(e.target.value as ApplicationStatus | "");
          }}
        >
          <option value="">All statuses</option>
          {APPLICATION_STATUSES.map((s) => (
            <option key={s} value={s}>
              {STATUS_LABELS[s]}
            </option>
          ))}
        </select>
      </div>
      <div role="status" className="live-status">
        {loading ? "Loading applications…" : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {rows && rows.length === 0 && !error && (
        <p>
          {filter
            ? "No applications with this status."
            : "No applications logged yet. Open a tailored resume and choose Log as application."}
        </p>
      )}
      {rows && rows.length > 0 && (
        <table className="data-table">
          <caption>Your applications, newest first</caption>
          <thead>
            <tr>
              <th scope="col">Job</th>
              <th scope="col">Status</th>
              <th scope="col">Applied</th>
              <th scope="col">Resume sent</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((a) => (
              <tr key={a.id}>
                <th scope="row">
                  <Link to={`/applications/${encodeURIComponent(a.id)}`}>
                    {a.job_title || "Untitled role"}
                    {a.job_company ? ` at ${a.job_company}` : ""}
                  </Link>
                </th>
                <td>{STATUS_LABELS[a.status]}</td>
                <td>{formatDay(a.applied_at)}</td>
                <td>
                  {a.tailored_resume_id ? (
                    <Link to={`/tailored/${encodeURIComponent(a.tailored_resume_id)}`}>
                      Profile version {a.profile_version_number ?? "–"}
                    </Link>
                  ) : (
                    "Removed"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
