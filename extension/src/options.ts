import { DEFAULTS, loadSettings, normalizeBaseUrl, saveSettings } from "./settings";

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
      const b = normalizeBaseUrl(backend.value);
      const a = normalizeBaseUrl(app.value);
      if (!b || !a) {
        errorBox.textContent = "Both addresses must be valid http:// or https:// URLs.";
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
