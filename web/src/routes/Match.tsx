import { useEffect, useId, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { ApiError, getJobMatch, listProfiles, tailor } from "../api/client";
import type { Gap, MatchReport, ProfileSummary, RequirementCoverage } from "../api/types";
import { ErrorAlert } from "../components/common";
import { useRemoteConsent } from "../components/RemoteConsent";
import { useLoad } from "../components/useLoad";

const GROUPS = [
  { status: "covered", title: "Covered", icon: "✔" },
  { status: "partial", title: "Partial", icon: "◐" },
  { status: "missing", title: "Missing", icon: "✖" },
] as const;

const PRIORITY_LABEL = { must: "Must-have", nice: "Nice-to-have" } as const;

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : "Something went wrong. Please try again.";
}

function pct(value: number): string {
  return `${Math.round(value)}%`;
}

export function ScoreMeter({ report }: { report: MatchReport }) {
  const score = Math.round(report.match_score);
  const labelId = useId();
  return (
    <section aria-labelledby={labelId} className="card">
      <h2 id={labelId}>Match score</h2>
      <p className="score">{score} / 100</p>
      <div
        role="meter"
        aria-labelledby={labelId}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={score}
        aria-valuetext={`${score} out of 100`}
        className="meter"
      >
        <div className="meter-fill" style={{ width: `${score}%` }} />
      </div>
      <ul className="plain-list">
        <li>
          Requirements: {report.covered_count} covered, {report.partial_count} partial,{" "}
          {report.missing_count} missing
        </li>
        {report.must_have_coverage != null && (
          <li>Must-have coverage: {pct(report.must_have_coverage)}</li>
        )}
        <li>
          Keyword coverage:{" "}
          {report.keyword_coverage == null
            ? "no keywords listed"
            : `${pct(report.keyword_coverage)} (${(report.keywords_covered ?? []).length} of ${
                (report.keywords_covered ?? []).length + (report.keywords_missing ?? []).length
              })`}
        </li>
      </ul>
    </section>
  );
}

function Requirement({ item }: { item: RequirementCoverage }) {
  const supporting = item.supporting ?? [];
  const sources = item.skill_sources ?? [];
  const missingSkills = item.missing_skills ?? [];
  const impliedSkills = item.implied_skills ?? [];
  return (
    <li>
      <p>
        <strong>{item.text}</strong> <span className="muted">({PRIORITY_LABEL[item.priority]})</span>
      </p>
      {(item.matched_skills ?? []).length > 0 && (
        <p>Skills found: {item.matched_skills?.join(", ")}</p>
      )}
      {impliedSkills.length > 0 && <p>Only implied by related skills: {impliedSkills.join(", ")}</p>}
      {missingSkills.length > 0 && <p>Skills not in your profile: {missingSkills.join(", ")}</p>}
      {sources.length > 0 && <p className="muted">Listed in: {sources.join("; ")}</p>}
      {supporting.length > 0 && (
        <ul className="plain-list" aria-label={`Supporting bullets for ${item.text}`}>
          {supporting.map((b) => (
            <li key={b.bullet_id}>
              <blockquote className="quote">{b.text}</blockquote>
              <p className="muted">
                Bullet {b.bullet_id} · {b.reason}
              </p>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function RequirementGroups({ report }: { report: MatchReport }) {
  return (
    <>
      {GROUPS.map((group) => {
        const items = report.requirements.filter((r) => r.status === group.status);
        const id = `group-${group.status}`;
        return (
          <section key={group.status} aria-labelledby={id}>
            <h2 id={id}>
              <span aria-hidden="true">{group.icon} </span>
              {group.title} ({items.length})
            </h2>
            {items.length === 0 ? (
              <p className="muted">None.</p>
            ) : (
              <ul className="plain-list">
                {items.map((r) => (
                  <Requirement key={r.requirement_id} item={r} />
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </>
  );
}

function GapList({ gaps }: { gaps: Gap[] }) {
  return (
    <section aria-labelledby="gaps-heading">
      <h2 id="gaps-heading">Gaps ({gaps.length})</h2>
      {gaps.length === 0 ? (
        <p className="muted">No missing requirements.</p>
      ) : (
        <ol>
          {gaps.map((g) => (
            <li key={g.requirement_id}>
              {g.text} <span className="muted">({PRIORITY_LABEL[g.priority]})</span>
              {(g.missing_skills ?? []).length > 0 && (
                <> – missing skills: {g.missing_skills?.join(", ")}</>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function ContinuePanel({ jobId, profileId }: { jobId: string; profileId: string }) {
  const navigate = useNavigate();
  const [running, setRunning] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const consent = useRemoteConsent();

  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setElapsed((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, [running]);

  async function onContinue() {
    setError(null);
    setElapsed(0);
    setRunning(true);
    try {
      if (!(await consent.ensure())) return;
      const result = await tailor({ profile_id: profileId, job_id: jobId, max_pages: 1 });
      navigate(`/tailored/${result.tailored_id}/review`, { state: { report: result.report } });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setRunning(false);
    }
  }

  return (
    <section aria-labelledby="continue-heading" className="card">
      <h2 id="continue-heading">Next step</h2>
      <button type="button" onClick={onContinue} disabled={running}>
        Continue to tailor
      </button>
      <div role="status" className="live-status">
        {running ? `Tailoring your resume… ${elapsed} s elapsed. This usually takes under a minute.` : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {consent.dialog}
    </section>
  );
}

function ProfilePicker({ onPick }: { onPick: (id: string) => void }) {
  const profiles = useLoad<ProfileSummary[]>(listProfiles);
  const [choice, setChoice] = useState("");
  const list = profiles.data ?? [];
  const selected = choice || list[0]?.id || "";

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (selected) onPick(selected);
  }

  return (
    <form onSubmit={onSubmit} className="card" aria-label="Choose a profile">
      {profiles.error && <ErrorAlert>{profiles.error}</ErrorAlert>}
      {!profiles.loading && list.length === 0 && !profiles.error ? (
        <p>
          You need a profile first. <Link to="/onboarding">Upload a resume</Link>.
        </p>
      ) : (
        <>
          <div className="field">
            <label htmlFor="match-profile">Profile</label>
            <select id="match-profile" value={selected} onChange={(e) => setChoice(e.target.value)}>
              {list.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} (version {p.current_version_number ?? "–"})
                </option>
              ))}
            </select>
          </div>
          <button type="submit" disabled={!selected}>
            Show match report
          </button>
        </>
      )}
    </form>
  );
}

function MatchView({ jobId, profileId }: { jobId: string; profileId: string }) {
  const { data, error, loading } = useLoad(() => getJobMatch(jobId, profileId));
  return (
    <>
      <div role="status" className="live-status">
        {loading ? "Calculating match…" : data ? "Match report ready." : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {data && (
        <>
          <ScoreMeter report={data} />
          <RequirementGroups report={data} />
          <GapList gaps={data.gaps ?? []} />
          <ContinuePanel jobId={jobId} profileId={profileId} />
        </>
      )}
    </>
  );
}

export default function Match() {
  const { jobId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const profileId = params.get("profile") ?? "";

  return (
    <div>
      <h1>Match report</h1>
      <p>
        <Link to="/jobs/new">Back to new job</Link>
      </p>
      {profileId ? (
        <MatchView key={`${jobId}:${profileId}`} jobId={jobId} profileId={profileId} />
      ) : (
        <ProfilePicker onPick={(id) => setParams({ profile: id })} />
      )}
    </div>
  );
}
