// Settings. M1 has Appearance only; channel groups, renumbering, playout and Apple TV arrive in M2.
import { escapeHTML } from "./main.js";

const THEME_KEY = "primetime.theme";

function storedTheme() {
  try { return localStorage.getItem(THEME_KEY) || "auto"; } catch { return "auto"; }
}

export function applyTheme(theme) {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  try { theme === "auto" ? localStorage.removeItem(THEME_KEY) : localStorage.setItem(THEME_KEY, theme); } catch {}
}

export function renderSettings(view) {
  const theme = storedTheme();
  const options = [["auto", "Automatic"], ["light", "Light"], ["dark", "Dark"]];
  view.innerHTML = `
    <div class="page-head"><h1>Settings</h1></div>
    <section class="panel">
      <h2>Appearance</h2>
      <div class="segmented" role="group" aria-label="Theme">
        ${options.map(([value, label]) => `<button type="button" data-theme-option="${value}" aria-pressed="${value === theme}">${escapeHTML(label)}</button>`).join("")}
      </div>
      <p class="meta">Automatic follows your system's light or dark setting.</p>
    </section>
    <section class="panel">
      <h2>Coming in Milestone 2</h2>
      <p class="meta">Channel groups, renumbering, the playout panel and the server-wide Apple TV settings.</p>
    </section>`;
  view.querySelectorAll("[data-theme-option]").forEach((button) => {
    button.addEventListener("click", () => {
      applyTheme(button.dataset.themeOption);
      view.querySelectorAll("[data-theme-option]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
    });
  });
  return null;
}
