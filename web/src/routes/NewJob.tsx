import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { ApiError, analyzeJob, getDraft, listProfiles, tailor } from "../api/client";
import type { AnalyzeResponse, ProfileSummary, Requirement } from "../api/types";
import { ErrorAlert, wordCount } from "../components/common";
import { useRemoteConsent } from "../components/RemoteConsent";
import { useLoad } from "../components/useLoad";

export const MIN_WORDS = 50;

function RequirementList({ title, items }: { title: string; items: Requirement[] }) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId}>
        {title} ({items.length})
      </h3>
      {items.length === 0 ? (
        <p className="muted">None found.</p>
      ) : (
        <ul className="chips">
          {items.map((r) => (
            <li key={r.id} className="chip">
              {r.text}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : "Something went wrong. Please try again.";
}

function TailorPanel({ analysis }: { analysis: AnalyzeResponse }) {
  const navigate = useNavigate();
  const profiles = useLoad<ProfileSummary[]>(listProfiles);
  const [profileId, setProfileId] = useState("");
  const [maxPages, setMaxPages] = useState<1 | 2>(1);
  const [running, setRunning] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const consent = useRemoteConsent();

  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setElapsed((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, [running]);

  const list = profiles.data ?? [];
  const selected = profileId || list[0]?.id || "";

  async function onTailor(event: FormEvent) {
    event.preventDefault();
    if (!selected) return;
    setError(null);
    setElapsed(0);
    setRunning(true);
    try {
      if (!(await consent.ensure())) return;
      const result = await tailor({
        profile_id: selected,
        job_id: analysis.job_id,
        max_pages: maxPages,
      });
      navigate(`/tailored/${result.tailored_id}/review`, { state: { report: result.report } });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setRunning(false);
    }
  }

  return (
    <form onSubmit={onTailor} className="card" aria-labelledby="tailor-heading">
      <h2 id="tailor-heading">Tailor your resume</h2>
      <p className="muted">
        Check how well your profile fits this job first, or tailor straight away.
      </p>
      {profiles.error && <ErrorAlert>{profiles.error}</ErrorAlert>}
      {!profiles.loading && list.length === 0 && !profiles.error ? (
        <p>
          You need a profile first. <Link to="/onboarding">Upload a resume</Link>.
        </p>
      ) : (
        <>
          <div className="field">
            <label htmlFor="profile">Profile</label>
            <select
              id="profile"
              value={selected}
              disabled={running}
              onChange={(e) => setProfileId(e.target.value)}
            >
              {list.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} (version {p.current_version_number ?? "–"})
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="max-pages">Maximum pages</label>
            <select
              id="max-pages"
              value={maxPages}
              disabled={running}
              onChange={(e) => setMaxPages(Number(e.target.value) === 2 ? 2 : 1)}
            >
              <option value="1">1 page</option>
              <option value="2">2 pages</option>
            </select>
          </div>
          <div className="button-row">
            <button type="submit" disabled={running || !selected}>
              Tailor now
            </button>
            <button
              type="button"
              className="secondary"
              disabled={running || !selected}
              onClick={() =>
                navigate(
                  `/jobs/${encodeURIComponent(analysis.job_id)}/match?profile=${encodeURIComponent(selected)}`,
                )
              }
            >
              See match report
            </button>
          </div>
        </>
      )}
      <div role="status" className="live-status">
        {running ? `Tailoring your resume… ${elapsed} s elapsed. This usually takes under a minute.` : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {consent.dialog}
    </form>
  );
}

// Drafts are single-use on the server; remember the in-flight read so React StrictMode's
// double-mounted effect does not consume the draft twice.
const draftReads = new Map<string, ReturnType<typeof getDraft>>();
function readDraftOnce(id: string): ReturnType<typeof getDraft> {
  let p = draftReads.get(id);
  if (!p) {
    p = getDraft(id);
    draftReads.set(id, p);
  }
  return p;
}

function sourceLabel(url: string | null | undefined): string {
  if (!url) return "the browser extension";
  try {
    return new URL(url).hostname || "the browser extension";
  } catch {
    return "the browser extension";
  }
}

export default function NewJob() {
  const [params] = useSearchParams();
  const draftId = params.get("draft");
  const [imported, setImported] = useState<string | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [title, setTitle] = useState("");
  const [company, setCompany] = useState("");
  const [url, setUrl] = useState("");
  const [analysis, setAnalysis] = useState<AnalyzeResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const words = wordCount(text);
  const jdRef = useRef<HTMLTextAreaElement>(null);
  const [jdError, setJdError] = useState(false);
  const consent = useRemoteConsent();

  useEffect(() => {
    if (!draftId) return;
    let cancelled = false;
    readDraftOnce(draftId)
      .then((draft) => {
        if (cancelled) return;
        // The imported text is untrusted page content; it only fills the form and is analyzed
        // (sanitised, treated as data) when the user presses "Analyze job".
        setText(draft.jd_text);
        setTitle(draft.title ?? "");
        setCompany(draft.company ?? "");
        setUrl(draft.url ?? "");
        setImported(sourceLabel(draft.url));
      })
      .catch((err) => {
        if (!cancelled) {
          setImportError(
            err instanceof ApiError && err.status === 404
              ? "That imported job was already opened, has expired, or was not found (imports can be used once, so refreshing the page loses it). Paste the job description or send it again from the extension."
              : errorText(err),
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [draftId]);

  async function onAnalyze(event: FormEvent) {
    event.preventDefault();
    setAnalysis(null);
    if (words < MIN_WORDS) {
      setJdError(true);
      jdRef.current?.focus();
      setError(
        `That job description is too short to analyze (${words} words). Paste at least ${MIN_WORDS} words.`,
      );
      return;
    }
    setError(null);
    setJdError(false);
    setBusy(true);
    try {
      if (!(await consent.ensure())) return;
      setAnalysis(await analyzeJob({ jd_text: text, title, company, url }));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  const a = analysis?.analysis;

  return (
    <div>
      <h1>New job</h1>
      {imported && (
        <p role="status" className="muted">
          Imported from {imported}. Review the text before analyzing.
        </p>
      )}
      {importError && <ErrorAlert>{importError}</ErrorAlert>}
      <form onSubmit={onAnalyze} aria-label="Job details">
        <div className="field">
          <label htmlFor="jd">Job description</label>
          <textarea
            id="jd"
            rows={12}
            ref={jdRef}
            value={text}
            aria-invalid={jdError || undefined}
            aria-describedby={jdError ? "jd-count jd-error" : "jd-count"}
            onChange={(e) => setText(e.target.value)}
          />
          <p id="jd-count" className="muted">
            {`${words} ${words === 1 ? "word" : "words"} (at least ${MIN_WORDS} needed)`}
          </p>
        </div>
        <div className="field-row">
          <div className="field">
            <label htmlFor="company">Company (optional)</label>
            <input id="company" value={company} onChange={(e) => setCompany(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="title">Job title (optional)</label>
            <input id="title" value={title} onChange={(e) => setTitle(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="url">Job URL (optional)</label>
            <input
              id="url"
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </div>
        </div>
        <button type="submit" disabled={busy}>
          Analyze job
        </button>
      </form>
      <div role="status" className="live-status">
        {busy ? "Analyzing the job description…" : a ? "Analysis complete." : ""}
      </div>
      {error && <ErrorAlert id={jdError ? "jd-error" : undefined}>{error}</ErrorAlert>}
      {consent.dialog}

      {analysis && a && (
        <section aria-labelledby="analysis-heading">
          <h2 id="analysis-heading">What this role needs</h2>
          <p>
            <strong>{a.title || "Untitled role"}</strong>
            {a.company ? ` at ${a.company}` : ""} · Seniority: <strong>{a.seniority}</strong>
          </p>
          <RequirementList title="Must-haves" items={a.must_haves ?? []} />
          <RequirementList title="Nice-to-haves" items={a.nice_to_haves ?? []} />
          <section aria-labelledby="keywords-heading">
            <h3 id="keywords-heading">Keywords ({(a.keywords ?? []).length})</h3>
            {(a.keywords ?? []).length === 0 ? (
              <p className="muted">None found.</p>
            ) : (
              <ul className="chips">
                {(a.keywords ?? []).map((k) => (
                  <li key={k} className="chip">
                    {k}
                  </li>
                ))}
              </ul>
            )}
          </section>
          <TailorPanel analysis={analysis} />
        </section>
      )}
    </div>
  );
}
