export interface Settings {
  backendUrl: string;
  appUrl: string;
}

export const DEFAULTS: Settings = {
  backendUrl: "http://localhost:8010",
  appUrl: "http://localhost:5174",
};

/** Accept only http(s) URLs; return them without a trailing slash, or null if invalid. */
export function normalizeBaseUrl(value: string): string | null {
  try {
    const u = new URL(value.trim());
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    return `${u.origin}${u.pathname.replace(/\/+$/, "")}`;
  } catch {
    return null;
  }
}

/**
 * The backend must be the local default (port 8010 on localhost / 127.0.0.1): that is all the
 * manifest's host_permissions and CSP allow. Returns the normalised URL or null.
 */
export function normalizeBackendUrl(value: string): string | null {
  const normalized = normalizeBaseUrl(value);
  if (!normalized) return null;
  const u = new URL(normalized);
  const localHost = u.hostname === "localhost" || u.hostname === "127.0.0.1";
  return u.protocol === "http:" && localHost && u.port === "8010" ? normalized : null;
}

export async function loadSettings(): Promise<Settings> {
  const stored = (await chrome.storage.sync.get(DEFAULTS as unknown as Record<string, unknown>)) as Partial<Settings>;
  return {
    backendUrl: normalizeBackendUrl(stored.backendUrl ?? "") ?? DEFAULTS.backendUrl,
    appUrl: normalizeBaseUrl(stored.appUrl ?? "") ?? DEFAULTS.appUrl,
  };
}

export async function saveSettings(settings: Settings): Promise<void> {
  await chrome.storage.sync.set({ ...settings });
}
