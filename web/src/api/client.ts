import type {
  AnalyzeResponse,
  ApplicationDetail,
  ApplicationOut,
  ApplicationStatus,
  CoverLetterOut,
  CoverLetterResponse,
  DecisionValue,
  DraftOut,
  DiffOut,
  JobSummary,
  MatchReport,
  MasterProfile,
  Paper,
  TemplateInfo,
  TemplateName,
  ParseResponse,
  ProfileOut,
  ProfileSummary,
  TailoredOut,
  TailoredResume,
  TailoredSummaryOut,
  TailorResponse,
  VersionOut,
  VersionSummary,
  AtsReport,
  LlmInfo,
  SuccessMetrics,
} from "./types";

export const API_BASE = "/api";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

/** FastAPI errors: `detail` is a string, or a list of `{loc, msg}` validation errors. */
export function formatDetail(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (item && typeof item === "object" && "msg" in item) {
          const { msg, loc } = item as { msg: unknown; loc?: unknown };
          const where = Array.isArray(loc)
            ? loc.filter((p) => p !== "body").join(" › ")
            : "";
          return where ? `${where}: ${String(msg)}` : String(msg);
        }
        return null;
      })
      .filter((p): p is string => p !== null);
    if (parts.length) return parts.join("; ");
  }
  return fallback;
}

async function toApiError(res: Response): Promise<ApiError> {
  let detail: unknown;
  try {
    detail = ((await res.json()) as { detail?: unknown }).detail;
  } catch {
    detail = undefined;
  }
  return new ApiError(
    res.status,
    formatDetail(detail, `Request failed (${res.status}).`),
    detail,
  );
}

export interface RequestOptions {
  /** Aborts the request (e.g. on unmount). An abort rejects with an `AbortError`, not an ApiError. */
  signal?: AbortSignal;
  /** Milliseconds before the request is given up on. Defaults to 60 s. */
  timeoutMs?: number;
}

export const DEFAULT_TIMEOUT_MS = 60_000;
/** Model-backed calls (analyze, tailor, cover letter) can legitimately take minutes. */
export const LONG_TIMEOUT_MS = 180_000;

export const TIMEOUT_MESSAGE =
  "The server took too long to respond. Please try again; if it keeps happening, check that the backend and your language-model provider are running.";

export function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

async function send(
  path: string,
  init?: RequestInit,
  opts: RequestOptions = {},
): Promise<Response> {
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, opts.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  const external = opts.signal;
  const onExternalAbort = () => controller.abort();
  if (external) {
    if (external.aborted) controller.abort();
    else external.addEventListener("abort", onExternalAbort, { once: true });
  }
  let res: Response;
  try {
    const headers = new Headers(init?.headers);
    headers.set("X-RT-Client", "web");
    res = await fetch(`${API_BASE}${path}`, { ...init, headers, signal: controller.signal });
  } catch (err) {
    if (timedOut) throw new ApiError(0, TIMEOUT_MESSAGE);
    if (external?.aborted || isAbortError(err)) {
      throw err instanceof Error ? err : new DOMException("Aborted", "AbortError");
    }
    throw new ApiError(
      0,
      "Could not reach the server. Check that the backend is running.",
    );
  } finally {
    clearTimeout(timer);
    external?.removeEventListener("abort", onExternalAbort);
  }
  if (!res.ok) throw await toApiError(res);
  return res;
}

async function json<T>(
  path: string,
  init?: RequestInit,
  opts?: RequestOptions,
): Promise<T> {
  return (await send(path, init, opts)).json() as Promise<T>;
}

function jsonBody(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export function parseResume(file: File): Promise<ParseResponse> {
  const form = new FormData();
  form.append("file", file);
  return json<ParseResponse>("/profiles/parse", { method: "POST", body: form });
}

export const listProfiles = (signal?: AbortSignal) =>
  json<ProfileSummary[]>("/profiles?limit=200", undefined, { signal });
export const getVersion = (id: string, n: number) =>
  json<VersionOut>(`/profiles/${encodeURIComponent(id)}/versions/${n}`);
export const getProfile = (id: string, signal?: AbortSignal) =>
  json<ProfileOut>(`/profiles/${encodeURIComponent(id)}`, undefined, { signal });
export const listVersions = (id: string) =>
  json<VersionSummary[]>(`/profiles/${encodeURIComponent(id)}/versions`);

export async function deleteProfile(id: string): Promise<void> {
  await send(`/profiles/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** Permanently delete every profile, job, resume, letter, application and upload. */
export async function deleteAllData(): Promise<void> {
  await send("/me", { method: "DELETE" });
}

export function createProfile(body: {
  profile: MasterProfile;
  name?: string | null;
  upload_id?: string | null;
  filename?: string;
  content_type?: string;
}): Promise<ProfileOut> {
  const payload: Record<string, unknown> = { profile: body.profile };
  if (body.name) payload.name = body.name;
  if (body.upload_id) {
    payload.upload_id = body.upload_id;
    payload.filename = body.filename ?? "";
    payload.content_type = body.content_type ?? "";
  }
  return json<ProfileOut>("/profiles", jsonBody("POST", payload));
}

export function replaceProfile(
  id: string,
  profile: MasterProfile,
  note = "",
): Promise<ProfileOut> {
  const query = note ? `?note=${encodeURIComponent(note)}` : "";
  return json<ProfileOut>(
    `/profiles/${encodeURIComponent(id)}${query}`,
    jsonBody("PUT", profile),
  );
}

export const listJobs = (signal?: AbortSignal) =>
  json<JobSummary[]>("/jobs", undefined, { signal });

export const getDraft = (id: string) =>
  json<DraftOut>(`/jobs/drafts/${encodeURIComponent(id)}`);

export function analyzeJob(body: {
  jd_text: string;
  title?: string;
  company?: string;
  url?: string;
}): Promise<AnalyzeResponse> {
  const payload: Record<string, string> = { jd_text: body.jd_text };
  for (const key of ["title", "company", "url"] as const) {
    const value = body[key]?.trim();
    if (value) payload[key] = value;
  }
  return json<AnalyzeResponse>("/jobs/analyze", jsonBody("POST", payload), {
    timeoutMs: LONG_TIMEOUT_MS,
  });
}

export function tailor(body: {
  profile_id: string;
  job_id: string;
  max_pages: 1 | 2;
}): Promise<TailorResponse> {
  return json<TailorResponse>("/tailor", jsonBody("POST", body), { timeoutMs: LONG_TIMEOUT_MS });
}

export const getJobMatch = (jobId: string, profileId: string) =>
  json<MatchReport>(
    `/jobs/${encodeURIComponent(jobId)}/match?profile_id=${encodeURIComponent(profileId)}`,
  );
export const getTailoredMatch = (id: string, signal?: AbortSignal) =>
  json<MatchReport>(`/tailored/${encodeURIComponent(id)}/match`, undefined, { signal });

export const listTailored = (signal?: AbortSignal) =>
  json<TailoredSummaryOut[]>("/tailored", undefined, { signal });
export const getTailored = (id: string, signal?: AbortSignal) =>
  json<TailoredOut>(`/tailored/${encodeURIComponent(id)}`, undefined, { signal });

export const listTemplates = () => json<TemplateInfo[]>("/render/templates");

export function pdfUrl(
  id: string,
  paper: Paper,
  template: TemplateName,
): string {
  return `${API_BASE}/tailored/${encodeURIComponent(id)}/pdf?paper=${paper}&template=${template}`;
}

export function docxUrl(id: string, paper: Paper): string {
  return `${API_BASE}/tailored/${encodeURIComponent(id)}/docx?paper=${paper}`;
}

export async function fetchPdf(
  id: string,
  paper: Paper,
  template: TemplateName,
  signal?: AbortSignal,
): Promise<Blob> {
  const res = await send(
    `/tailored/${encodeURIComponent(id)}/pdf?paper=${paper}&template=${template}`,
    undefined,
    { signal },
  );
  return res.blob();
}

export function atsCheck(
  resume: TailoredResume,
  template: TemplateName,
  paper: Paper,
): Promise<AtsReport> {
  return json<AtsReport>(
    `/render/ats-check?template=${template}&paper=${paper}`,
    jsonBody("POST", resume),
  );
}

export const getLlmInfo = (signal?: AbortSignal) =>
  json<LlmInfo>("/settings/llm", undefined, { signal });

export const getDiff = (id: string) =>
  json<DiffOut>(`/tailored/${encodeURIComponent(id)}/diff`);

export function postDecisions(
  id: string,
  decisions: { target_id: string; decision: DecisionValue }[],
): Promise<DiffOut> {
  return json<DiffOut>(
    `/tailored/${encodeURIComponent(id)}/decisions`,
    jsonBody("POST", { decisions }),
  );
}

function bulletEditPath(id: string, bulletId: string): string {
  return `/tailored/${encodeURIComponent(id)}/bullets/${encodeURIComponent(bulletId)}/edit`;
}

/** Save the user's own text for one bullet; the server re-verifies it and returns the diff. */
export function putBulletEdit(id: string, bulletId: string, text: string): Promise<DiffOut> {
  return json<DiffOut>(bulletEditPath(id, bulletId), jsonBody("PUT", { text }));
}

/** Go back to the generated text of one bullet. */
export function revertBulletEdit(id: string, bulletId: string): Promise<DiffOut> {
  return json<DiffOut>(bulletEditPath(id, bulletId), { method: "DELETE" });
}

export const listApplications = (status?: ApplicationStatus, signal?: AbortSignal) =>
  json<ApplicationOut[]>(
    `/applications?limit=200${status ? `&status=${encodeURIComponent(status)}` : ""}`,
    undefined,
    { signal },
  );
export const getApplication = (id: string) =>
  json<ApplicationDetail>(`/applications/${encodeURIComponent(id)}`);
export const createApplication = (body: {
  tailored_resume_id: string;
  status: ApplicationStatus;
  applied_at?: string | null;
  callback?: boolean;
  notes?: string;
}) => json<ApplicationDetail>("/applications", jsonBody("POST", body));
export const updateApplication = (
  id: string,
  body: {
    status?: ApplicationStatus;
    applied_at?: string | null;
    callback?: boolean;
    notes?: string;
  },
) => json<ApplicationDetail>(`/applications/${encodeURIComponent(id)}`, jsonBody("PATCH", body));
/** PRD success metrics: user edits per tailored resume and the interview callback rate. */
export const getMetrics = (signal?: AbortSignal) =>
  json<SuccessMetrics>("/metrics", undefined, { signal });
export async function deleteApplication(id: string): Promise<void> {
  await send(`/applications/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function createCoverLetter(tailoredId: string): Promise<CoverLetterResponse> {
  return json<CoverLetterResponse>(
    `/tailored/${encodeURIComponent(tailoredId)}/cover-letter`,
    { method: "POST" },
    { timeoutMs: LONG_TIMEOUT_MS },
  );
}

export const getCoverLetter = (id: string) =>
  json<CoverLetterOut>(`/cover-letters/${encodeURIComponent(id)}`);

export function coverPdfUrl(id: string, paper: Paper): string {
  return `${API_BASE}/cover-letters/${encodeURIComponent(id)}/pdf?paper=${paper}`;
}

export function coverTxtUrl(id: string): string {
  return `${API_BASE}/cover-letters/${encodeURIComponent(id)}/txt`;
}
