import { useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router-dom";

import { ApiError, parseResume } from "../api/client";
import { ErrorAlert } from "../components/common";

export const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;

export function validateFile(file: File): string | null {
  if (!/\.(pdf|docx)$/i.test(file.name)) {
    return "Unsupported file type. Please upload a PDF or DOCX resume.";
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return `This file is ${(file.size / 1024 / 1024).toFixed(1)} MB. The limit is 5 MB.`;
  }
  return null;
}

function friendlyParseError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 413) return "That file is too large. The limit is 5 MB.";
    if (err.status === 415) return "That file type is not supported. Please upload a PDF or DOCX.";
    if (err.status === 422) {
      return `We could not read text from that file (${err.message}). Is it a scanned image?`;
    }
    return err.message;
  }
  return "Something went wrong while parsing your resume.";
}

export default function Onboarding() {
  const navigate = useNavigate();
  const inputRef = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);

  async function handleFile(file: File | undefined) {
    if (!file) return;
    const problem = validateFile(file);
    if (problem) {
      setError(problem);
      return;
    }
    setError(null);
    setBusy(true);
    try {
      const result = await parseResume(file);
      navigate("/profiles/new", {
        state: {
          profile: result.profile,
          upload_id: result.upload_id,
          warnings: result.warnings,
          filename: file.name,
          content_type: file.type,
        },
      });
    } catch (err) {
      setError(friendlyParseError(err));
      setBusy(false);
    }
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    void handleFile(event.dataTransfer.files[0]);
  }

  return (
    <div>
      <h1>Upload your resume</h1>
      <p>
        Upload a PDF or DOCX (up to 5 MB). We will turn it into an editable master profile that you
        review before anything is saved.
      </p>

      <div
        className={`dropzone${dragging ? " dragging" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
      >
        <p>Drag and drop your resume here, or</p>
        <input
          id="resume-file"
          ref={inputRef}
          type="file"
          className="visually-input"
          accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
          disabled={busy}
          onChange={(e) => {
            void handleFile(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <label htmlFor="resume-file" className="button">
          Choose a file
        </label>
        <p className="muted">PDF or DOCX, maximum 5 MB</p>
      </div>

      <div role="status" className="live-status">
        {busy ? "Parsing your resume…" : ""}
      </div>
      {error && (
        <>
          <ErrorAlert>{error}</ErrorAlert>
          <p>
            You can still{" "}
            <Link to="/profiles/new" state={{ profile: null }}>
              enter your profile manually
            </Link>
            .
          </p>
        </>
      )}

      <hr />
      <p>
        No resume handy?{" "}
        <Link to="/profiles/new" state={{ profile: null }} className="button secondary">
          Start from a blank profile
        </Link>
      </p>
    </div>
  );
}
