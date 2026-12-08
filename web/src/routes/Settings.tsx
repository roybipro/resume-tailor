import { useId, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import { ApiError, deleteAllData, getLlmInfo } from "../api/client";
import { ErrorAlert, LiveStatus } from "../components/common";
import { useLoad } from "../components/useLoad";

export const CONFIRM_WORD = "DELETE";

export default function Settings() {
  const navigate = useNavigate();
  const inputId = useId();
  const hintId = useId();
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");

  const llm = useLoad((signal) => getLlmInfo(signal));
  const armed = typed === CONFIRM_WORD;

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!armed || busy) return;
    setBusy(true);
    setError(null);
    setStatus("Deleting all your data…");
    try {
      await deleteAllData();
      setStatus("All your data has been deleted.");
      navigate("/onboarding", { state: { dataDeleted: true } });
    } catch (err) {
      setStatus("");
      setError(
        err instanceof ApiError
          ? `Could not delete your data: ${err.message}`
          : "Could not delete your data. Please try again.",
      );
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="settings-heading">
      <h1 id="settings-heading">Settings &amp; privacy</h1>

      <section aria-labelledby="privacy-heading">
        <h2 id="privacy-heading">Your data</h2>
        <p>
          Resume Tailor runs on your own computer. Your profiles and their version history, jobs,
          tailored resumes, cover letters and applications are stored in the local database, and
          the resume files you upload are stored encrypted on disk. Nothing is shared with other
          users, and there is no account.
        </p>
        <p>
          When you tailor a resume or write a cover letter, the relevant text is sent to the
          language-model provider configured on the backend. That is the only data that leaves
          your machine.
        </p>
        <p>
          <strong>AI provider:</strong>{" "}
          {llm.data
            ? llm.data.provider === "anthropic"
              ? `Anthropic (${llm.data.model ?? "default model"}). Your bullet text, summary and job descriptions are sent to Anthropic over the internet when you analyze, tailor or write; contact details are not.`
              : llm.data.provider === "ollama"
                ? `Ollama (${llm.data.model ?? "default model"}), running on your own machine. Nothing is sent over the internet.`
                : "Built-in offline test provider. Nothing is sent over the internet."
            : llm.error
              ? "Could not be determined."
              : "Loading…"}
        </p>
      </section>

      <section aria-labelledby="danger-heading" className="danger-zone">
        <h2 id="danger-heading">Delete all my data</h2>
        <p>
          This permanently removes all profiles, versions, jobs, tailored resumes, cover letters,
          applications and uploaded files. It cannot be undone.
        </p>
        <form onSubmit={(e) => void onSubmit(e)} aria-labelledby="danger-heading">
          <div className="field">
            <label htmlFor={inputId}>Type {CONFIRM_WORD} to confirm</label>
            <input
              id={inputId}
              value={typed}
              autoComplete="off"
              spellCheck={false}
              aria-describedby={hintId}
              onChange={(e) => setTyped(e.target.value)}
            />
            <p id={hintId} className="muted">
              The button stays disabled until you type {CONFIRM_WORD} in capital letters.
            </p>
          </div>
          <button type="submit" className="danger" disabled={!armed || busy}>
            Delete all my data
          </button>
        </form>
        <LiveStatus>{status}</LiveStatus>
        {error && <ErrorAlert>{error}</ErrorAlert>}
      </section>
    </section>
  );
}
