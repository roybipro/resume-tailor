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
  TailoredSummaryOut,
  TailorResponse,
  VersionSummary,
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

async function send(path: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, init);
  } catch {
    throw new ApiError(
      0,
      "Could not reach the server. Check that the backend is running.",
    );
  }
  if (!res.ok) throw await toApiError(res);
  return res;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  return (await send(path, init)).json() as Promise<T>;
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

export const listProfiles = () => json<ProfileSummary[]>("/profiles");
export const getProfile = (id: string) =>
  json<ProfileOut>(`/profiles/${encodeURIComponent(id)}`);
export const listVersions = (id: string) =>
  json<VersionSummary[]>(`/profiles/${encodeURIComponent(id)}/versions`);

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

export const listJobs = () => json<JobSummary[]>("/jobs");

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
  return json<AnalyzeResponse>("/jobs/analyze", jsonBody("POST", payload));
}

export function tailor(body: {
  profile_id: string;
  job_id: string;
  max_pages: 1 | 2;
}): Promise<TailorResponse> {
  return json<TailorResponse>("/tailor", jsonBody("POST", body));
}

export const getJobMatch = (jobId: string, profileId: string) =>
  json<MatchReport>(
    `/jobs/${encodeURIComponent(jobId)}/match?profile_id=${encodeURIComponent(profileId)}`,
  );
export const getTailoredMatch = (id: string) =>
  json<MatchReport>(`/tailored/${encodeURIComponent(id)}/match`);

export const listTailored = () => json<TailoredSummaryOut[]>("/tailored");
export const getTailored = (id: string) =>
  json<TailoredOut>(`/tailored/${encodeURIComponent(id)}`);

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
): Promise<Blob> {
  const res = await send(
    `/tailored/${encodeURIComponent(id)}/pdf?paper=${paper}&template=${template}`,
  );
  return res.blob();
}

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

export const listApplications =(status?: ApplicationStatus) =>
  json<ApplicationOut[]>(`/applications${status ? `?status=${encodeURIComponent(status)}` : ""}`);
export const getApplication = (id: string) =>
  json<ApplicationDetail>(`/applications/${encodeURIComponent(id)}`);
export const createApplication = (body: {
  tailored_resume_id: string;
  status: ApplicationStatus;
  applied_at?: string | null;
  notes?: string;
}) => json<ApplicationDetail>("/applications", jsonBody("POST", body));
export const updateApplication = (
  id: string,
  body: { status?: ApplicationStatus; applied_at?: string | null; notes?: string },
) => json<ApplicationDetail>(`/applications/${encodeURIComponent(id)}`, jsonBody("PATCH", body));
export async function deleteApplication(id: string): Promise<void> {
  await send(`/applications/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function createCoverLetter(tailoredId: string): Promise<CoverLetterResponse> {
  return json<CoverLetterResponse>(
    `/tailored/${encodeURIComponent(tailoredId)}/cover-letter`,
    { method: "POST" },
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
