import { DEFAULTS, loadSettings, normalizeBackendUrl, normalizeBaseUrl, saveSettings } from "./settings";

async function main(): Promise<void> {
  const backend = document.getElementById("backend") as HTMLInputElement;
  const app = document.getElementById("app") as HTMLInputElement;
  const status = document.getElementById("status") as HTMLElement;
  const errorBox = document.getElementById("error") as HTMLElement;
  const current = await loadSettings();
  backend.value = current.backendUrl;
  app.value = current.appUrl;

  document.getElementById("form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void (async () => {
      const b = normalizeBackendUrl(backend.value);
      const a = normalizeBaseUrl(app.value);
      if (!b || !a) {
        errorBox.textContent = b
          ? "The app address must be a valid http:// or https:// URL."
          : "The backend address must be http://localhost:8010 or http://127.0.0.1:8010 (other hosts or ports need a manifest change).";
        errorBox.hidden = false;
        status.textContent = "";
        (b ? app : backend).focus();
        return;
      }
      errorBox.hidden = true;
      await saveSettings({ backendUrl: b, appUrl: a });
      backend.value = b;
      app.value = a;
      status.textContent = "Saved.";
    })();
  });
  document.getElementById("reset")?.addEventListener("click", () => {
    backend.value = DEFAULTS.backendUrl;
    app.value = DEFAULTS.appUrl;
    status.textContent = "Defaults restored. Press Save to keep them.";
  });
}

void main();
