import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";

import {
  ApiError,
  atsCheck,
  createCoverLetter,
  isAbortError,
  docxUrl,
  fetchPdf,
  getTailored,
  getTailoredMatch,
  listTemplates,
  pdfUrl,
} from "../api/client";
import type {
  AtsReport,
  Paper,
  ReportOut,
  TailoredResume,
  TailoredBullet,
  TemplateInfo,
  TemplateName,
} from "../api/types";
import LogApplication from "../components/ApplicationForm";
import { ErrorAlert } from "../components/common";
import { useRemoteConsent } from "../components/RemoteConsent";
import { useLoad } from "../components/useLoad";

const STATUS_LABEL: Record<TailoredBullet["status"], string> = {
  unchanged: "Unchanged",
  rephrased: "Rephrased",
  reverted: "Reverted to original (failed grounding check)",
  flagged: "Flagged for review",
};
const STATUS_ICON: Record<TailoredBullet["status"], string> = {
  unchanged: "=",
  rephrased: "✎",
  reverted: "↺",
  flagged: "⚠",
};

function StatusBadge({ status }: { status: TailoredBullet["status"] }) {
  return (
    <span className={`badge badge-${status}`}>
      <span aria-hidden="true">{STATUS_ICON[status]} </span>
      {STATUS_LABEL[status]}
    </span>
  );
}

function ReportSummary({ report }: { report: ReportOut }) {
  return (
    <section aria-labelledby="report-heading" className="card">
      <h2 id="report-heading">Tailoring report</h2>
      {report.status === "fallback" && (
        <p>
          <strong>Fallback used:</strong> the model output could not be used, so
          a deterministic selection was made from your profile.
        </p>
      )}
      <ul className="plain-list">
        <li>Unchanged bullets: {report.unchanged.length}</li>
        <li>Rephrased bullets: {report.rephrased.length}</li>
        <li>Reverted bullets: {report.reverted.length}</li>
        <li>Dropped to fit the page limit: {report.dropped.length}</li>
      </ul>
    </section>
  );
}

function MatchSummary({
  id,
  jobId,
  profileId,
}: {
  id: string;
  jobId: string;
  profileId?: string;
}) {
  const { data } = useLoad((signal) => getTailoredMatch(id, signal));
  if (!data) return null;
  const musts = data.requirements.filter((r) => r.priority === "must");
  const coveredMusts = musts.filter((r) => r.status === "covered").length;
  return (
    <section aria-labelledby="match-heading" className="card">
      <h2 id="match-heading">Match with this job</h2>
      <p>
        <strong>{Math.round(data.match_score)} / 100</strong> · {coveredMusts}{" "}
        of {musts.length} must-haves covered · {data.gaps.length}{" "}
        {data.gaps.length === 1 ? "gap" : "gaps"}
      </p>
      <p className="muted">This score is for this tailored resume only.</p>
      <p>
        <Link
          to={`/jobs/${encodeURIComponent(jobId)}/match${profileId ? `?profile=${encodeURIComponent(profileId)}` : ""}`}
        >
          Check your full profile against this job
        </Link>
      </p>
    </section>
  );
}

const PREVIEW_DEBOUNCE_MS = 300;

const DEFAULT_TEMPLATES: TemplateInfo[] = [
  {
    name: "classic",
    description:
      "Serif, single column, ruled section headings. The safe default.",
  },
  {
    name: "modern",
    description: "Sans-serif with a subtle accent rule under headings.",
  },
  {
    name: "compact",
    description: "Tighter spacing and smaller type for dense one-page resumes.",
  },
];

function AtsPanel({
  resume,
  paper,
  template,
}: {
  resume: TailoredResume;
  paper: Paper;
  template: TemplateName;
}) {
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<AtsReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run() {
    setBusy(true);
    setError(null);
    setReport(null);
    try {
      setReport(await atsCheck(resume, template, paper));
    } catch (err: unknown) {
      setError(
        err instanceof ApiError ? err.message : "Could not run the ATS check.",
      );
    } finally {
      setBusy(false);
    }
  }

  const missing = report?.missing ?? [];
  const outOfOrder = report?.out_of_order ?? [];
  return (
    <div className="ats-check">
      <p>
        <button
          type="button"
          className="secondary"
          onClick={() => void run()}
          disabled={busy}
        >
          {busy ? "Checking…" : "Check ATS readability"}
        </button>
      </p>
      <div role="status" className="live-status">
        {busy
          ? "Checking ATS readability…"
          : report
            ? `ATS check ${report.ok ? "passed" : "found problems"}: ${report.checked - missing.length} of ${report.checked} items read back, ${report.page_count} ${report.page_count === 1 ? "page" : "pages"}.`
            : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {report && (
        <section aria-labelledby="ats-heading" className="card">
          <h3 id="ats-heading">
            ATS readability: {report.ok ? "Pass" : "Needs attention"}
          </h3>
          <p>
            Text extracted from the PDF the way an applicant tracking system
            would read it: {report.checked - missing.length} of {report.checked}{" "}
            names, headings, summary and bullets were recovered (
            {report.page_count} {report.page_count === 1 ? "page" : "pages"}).
          </p>
          {missing.length > 0 && (
            <>
              <h4>Not found in the PDF text</h4>
              <ul>
                {missing.map((m, i) => (
                  <li key={`m${i}`}>
                    <span className="muted">{m.kind}:</span> {m.text}
                  </li>
                ))}
              </ul>
            </>
          )}
          {outOfOrder.length > 0 && (
            <>
              <h4>Read in the wrong order</h4>
              <ul>
                {outOfOrder.map((m, i) => (
                  <li key={`o${i}`}>
                    <span className="muted">{m.kind}:</span> {m.text}
                  </li>
                ))}
              </ul>
            </>
          )}
          {report.ok && <p>No problems found.</p>}
        </section>
      )}
    </div>
  );
}

function PdfPanel({ id, resume }: { id: string; resume: TailoredResume }) {
  const [paper, setPaper] = useState<Paper>("us-letter");
  const [template, setTemplate] = useState<TemplateName>("classic");
  const [templates, setTemplates] = useState<TemplateInfo[]>(DEFAULT_TEMPLATES);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    listTemplates().then(
      (list) => {
        if (active && list.length > 0) setTemplates(list);
      },
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    let created: string | null = null;
    const controller = new AbortController();
    // Debounce so quickly flipping paper/template does not queue several slow renders.
    const timer = setTimeout(() => {
      fetchPdf(id, paper, template, controller.signal).then(
        (blob) => {
          if (!active) return;
          if (typeof URL.createObjectURL === "function") {
            created = URL.createObjectURL(blob);
            setBlobUrl(created);
          }
          setError(null);
          setLoading(false);
        },
        (err: unknown) => {
          if (!active || isAbortError(err)) return;
          setBlobUrl(null);
          setError(
            err instanceof ApiError
              ? `Preview unavailable: ${err.message}`
              : "Preview unavailable.",
          );
          setLoading(false);
        },
      );
    }, PREVIEW_DEBOUNCE_MS);
    return () => {
      active = false;
      clearTimeout(timer);
      controller.abort();
      if (created) URL.revokeObjectURL(created);
    };
  }, [id, paper, template]);

  return (
    <section aria-labelledby="pdf-heading">
      <h2 id="pdf-heading">Export</h2>
      <fieldset className="template-picker">
        <legend>Template</legend>
        {templates.map((t) => (
          <div key={t.name} className="field">
            <label htmlFor={`template-${t.name}`}>
              <input
                type="radio"
                id={`template-${t.name}`}
                name="template"
                value={t.name}
                checked={template === t.name}
                aria-describedby={`template-${t.name}-desc`}
                onChange={() => {
                  setLoading(true);
                  setBlobUrl(null);
                  setTemplate(t.name);
                }}
              />{" "}
              {t.name.charAt(0).toUpperCase() + t.name.slice(1)}
            </label>
            <p id={`template-${t.name}-desc`} className="muted">
              {t.description}
            </p>
          </div>
        ))}
      </fieldset>
      <div className="field-row">
        <div className="field">
          <label htmlFor="paper">Paper size</label>
          <select
            id="paper"
            value={paper}
            onChange={(e) => {
              setLoading(true);
              setBlobUrl(null);
              setPaper(e.target.value === "a4" ? "a4" : "us-letter");
            }}
          >
            <option value="us-letter">Letter</option>
            <option value="a4">A4</option>
          </select>
        </div>
      </div>
      <div role="status" className="live-status">
        {loading
          ? "Rendering PDF preview…"
          : blobUrl
            ? "PDF preview ready."
            : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      <p>
        <a
          className="button"
          href={blobUrl ?? pdfUrl(id, paper, template)}
          download={`resume-${id.slice(0, 8)}.pdf`}
        >
          Download PDF
        </a>{" "}
        <a
          className="button"
          href={docxUrl(id, paper)}
          download={`resume-${id.slice(0, 8)}.docx`}
        >
          Download DOCX
        </a>
      </p>
      <AtsPanel resume={resume} paper={paper} template={template} />
      {blobUrl && (
        <object
          data={blobUrl}
          type="application/pdf"
          aria-label="Tailored resume PDF preview"
          title="Tailored resume PDF preview"
          className="pdf-preview"
        >
          <p>
            Your browser cannot display the PDF preview. Use the Download PDF
            link above.
          </p>
        </object>
      )}
    </section>
  );
}

function CoverLetterPanel({ id }: { id: string }) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const consent = useRemoteConsent();

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      if (!(await consent.ensure())) {
        setBusy(false);
        return;
      }
      const created = await createCoverLetter(id);
      navigate(`/cover-letters/${encodeURIComponent(created.cover_letter_id)}`);
    } catch (err: unknown) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Could not generate the cover letter.",
      );
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="cover-cta-heading" className="card">
      <h2 id="cover-cta-heading">Cover letter</h2>
      <p>
        Write a matching cover letter. Every sentence restates a bullet of this
        resume and is checked against it; nothing new is claimed.
      </p>
      <p>
        <button type="button" onClick={() => void generate()} disabled={busy}>
          {busy ? "Generating cover letter…" : "Generate cover letter"}
        </button>
      </p>
      <div role="status" className="live-status">
        {busy ? "Generating cover letter…" : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {consent.dialog}
    </section>
  );
}

export default function Tailored() {
  const { id = "" } = useParams();
  return <TailoredView key={id} id={id} />;
}

function TailoredView({ id }: { id: string }) {
  const location = useLocation();
  const report = (location.state as { report?: ReportOut } | null)?.report;
  const { data, error, loading } = useLoad((signal) => getTailored(id, signal));
  const resume = data?.resume;

  return (
    <div>
      <h1>Tailored resume</h1>
      <p>
        <Link to="/">Back to dashboard</Link>
      </p>
      {data && (
        <section aria-labelledby="review-cta-heading" className="card">
          <h2 id="review-cta-heading">Review the changes</h2>
          <p>
            See what was rephrased, compare each bullet with your original, and
            accept or reject changes. Your choices decide what the PDF below
            contains.
          </p>
          <p>
            <Link
              className="button"
              to={`/tailored/${encodeURIComponent(id)}/review`}
            >
              Review changes
            </Link>
          </p>
        </section>
      )}
      <div role="status" className="live-status">
        {loading ? "Loading tailored resume…" : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {report && <ReportSummary report={report} />}
      {data && (
        <MatchSummary
          id={id}
          jobId={data.job_id}
          profileId={
            (data as { profile_id?: string | null }).profile_id ?? undefined
          }
        />
      )}

      {resume && (
        <>
          <section aria-labelledby="resume-heading" className="resume">
            <h2 id="resume-heading">{resume.basics.name || "Your resume"}</h2>
            <p className="muted">
              {[
                resume.basics.email,
                resume.basics.phone,
                resume.basics.location,
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
            {resume.summary && (
              <>
                <h3>Summary</h3>
                <p>{resume.summary.text}</p>
                <p className="muted">
                  Sources: {resume.summary.source_ids.join(", ")}
                </p>
              </>
            )}
            {(resume.sections ?? []).map((section) => (
              <section
                key={section.kind}
                aria-labelledby={`section-${section.kind}`}
              >
                <h3 id={`section-${section.kind}`}>{section.title}</h3>
                {(section.entries ?? []).map((entry) => (
                  <article key={entry.source_entry_id} className="entry">
                    <h4>
                      {entry.title}
                      {entry.subtitle ? `, ${entry.subtitle}` : ""}
                    </h4>
                    <p className="muted">
                      {[
                        entry.location,
                        [entry.start, entry.end].filter(Boolean).join(" – "),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                    {entry.details && <p>{entry.details}</p>}
                    {(entry.skills ?? []).length > 0 && (
                      <p>{entry.skills?.join(", ")}</p>
                    )}
                    {(entry.bullets ?? []).length > 0 && (
                      <ul className="bullets">
                        {entry.bullets?.map((b) => (
                          <li key={b.source_bullet_id}>
                            <p>{b.text}</p>
                            <p className="bullet-meta">
                              <span className="muted">
                                Source: {b.source_bullet_id}
                              </span>{" "}
                              <StatusBadge status={b.status ?? "unchanged"} />
                            </p>
                            {(b.flags ?? []).length > 0 && (
                              <ul className="flags">
                                {b.flags?.map((f) => (
                                  <li key={f}>{f}</li>
                                ))}
                              </ul>
                            )}
                            {b.status === "reverted" && (
                              <p className="muted">
                                The rewrite could not be verified, so the
                                original text is shown.
                              </p>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </article>
                ))}
              </section>
            ))}
          </section>
          <LogApplication tailoredId={id} />
          <CoverLetterPanel id={id} />
          <PdfPanel id={id} resume={resume} />
        </>
      )}
    </div>
  );
}
