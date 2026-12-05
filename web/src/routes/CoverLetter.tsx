import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { coverPdfUrl, coverTxtUrl, getCoverLetter } from "../api/client";
import type { CoverLetter as Letter, CoverReport, Paper } from "../api/types";
import { ErrorAlert } from "../components/common";
import { useLoad } from "../components/useLoad";

const FALLBACK_TEXT: Record<string, string> = {
  llm_error: "the model could not be reached or returned unusable output",
  too_few_verified_sentences: "too few of the model's sentences passed the grounding check",
};

function LetterBody({ letter, showSources }: { letter: Letter; showSources: boolean }) {
  return (
    <article aria-labelledby="letter-heading" className="card cover-letter">
      <h2 id="letter-heading">{letter.name || "Your cover letter"}</h2>
      <p>{letter.greeting}</p>
      {letter.paragraphs.map((paragraph, p) => (
        <p key={p}>
          {paragraph.sentences.map((sentence, s) => (
            <span key={s}>
              {s > 0 ? " " : ""}
              {sentence.text}
              {showSources && sentence.kind === "factual" && (
                <small className="source-tag">
                  {" "}
                  (source{(sentence.source_ids ?? []).length === 1 ? "" : "s"}:{" "}
                  {(sentence.source_ids ?? []).join(", ")})
                </small>
              )}
            </span>
          ))}
        </p>
      ))}
      <p>
        {letter.closing}
        {letter.signature && (
          <>
            <br />
            {letter.signature}
          </>
        )}
      </p>
    </article>
  );
}

function Report({ report }: { report: CoverReport }) {
  const dropped = report.dropped ?? [];
  return (
    <section aria-labelledby="cover-report-heading" className="card">
      <h2 id="cover-report-heading">Grounding report</h2>
      {report.status === "fallback" && (
        <p>
          <strong>Fallback used:</strong>{" "}
          {FALLBACK_TEXT[report.fallback_reason ?? ""] ?? "the model output could not be used"},
          so the letter restates your top resume bullets word for word.
        </p>
      )}
      <ul className="plain-list">
        <li>Sentences proposed by the model: {report.proposed ?? 0}</li>
        <li>Verified sentences in the letter: {report.verified ?? 0}</li>
        <li>Sentences dropped: {dropped.length}</li>
        <li>Verification method: {report.method}</li>
      </ul>
      {dropped.length > 0 && (
        <>
          <h3>Dropped sentences</h3>
          <p className="muted">
            These sentences were not used because they could not be traced to your resume.
          </p>
          <ul className="dropped-list">
            {dropped.map((d) => (
              <li key={d.index}>
                <p>{d.text || "(empty sentence)"}</p>
                <p className="muted">
                  Cited: {d.source_ids.length ? d.source_ids.join(", ") : "nothing"}
                </p>
                <ul className="flags">
                  {d.reasons.map((reason, i) => (
                    <li key={i}>{reason}</li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

export default function CoverLetter() {
  const { id = "" } = useParams();
  return <CoverLetterView key={id} id={id} />;
}

function CoverLetterView({ id }: { id: string }) {
  const { data, error, loading } = useLoad(() => getCoverLetter(id));
  const [showSources, setShowSources] = useState(true);
  const [paper, setPaper] = useState<Paper>("us-letter");
  const short = id.slice(0, 8);

  return (
    <div>
      <h1>Cover letter</h1>
      <p>
        {data ? (
          <Link to={`/tailored/${encodeURIComponent(data.tailored_resume_id)}`}>
            Back to the tailored resume
          </Link>
        ) : (
          <Link to="/">Back to dashboard</Link>
        )}
      </p>
      <div role="status" className="live-status">
        {loading ? "Loading cover letter…" : ""}
      </div>
      {error && <ErrorAlert>{error}</ErrorAlert>}
      {data && (
        <>
          <p className="muted">
            Every sentence restates your resume and is checked against the bullets it cites. The
            greeting, opening line, thanks and sign-off are fixed text with the job title, company
            and your name filled in.
          </p>
          <div className="field">
            <label>
              <input
                type="checkbox"
                checked={showSources}
                onChange={(e) => setShowSources(e.target.checked)}
              />{" "}
              Show sources
            </label>
          </div>
          <LetterBody letter={data.letter} showSources={showSources} />
          <section aria-labelledby="cover-download-heading">
            <h2 id="cover-download-heading">Download</h2>
            <div className="field-row">
              <div className="field">
                <label htmlFor="cover-paper">Paper size</label>
                <select
                  id="cover-paper"
                  value={paper}
                  onChange={(e) => setPaper(e.target.value === "a4" ? "a4" : "us-letter")}
                >
                  <option value="us-letter">Letter</option>
                  <option value="a4">A4</option>
                </select>
              </div>
            </div>
            <p className="button-row">
              <a
                className="button"
                href={coverPdfUrl(id, paper)}
                download={`cover-letter-${short}.pdf`}
              >
                Download PDF
              </a>{" "}
              <a
                className="button secondary"
                href={coverTxtUrl(id)}
                download={`cover-letter-${short}.txt`}
              >
                Download text
              </a>
            </p>
          </section>
          <Report report={data.report} />
        </>
      )}
    </div>
  );
}
