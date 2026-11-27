// Router and app shell.
import { renderLibrary, closeDrawer } from "./library.js";
import { renderSettings, hasUnsavedSettings } from "./settings.js";
import { renderChannels, hasUnsavedChannels } from "./channels.js";
import { renderGuide } from "./guide.js";
import { renderCollections, hasUnsavedCollections } from "./collections.js";

const view = document.getElementById("view");
let cleanup = null;

export function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

export function toast(message) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2600);
}

export function formatRuntime(ticks) {
  if (!ticks) return "";
  const minutes = Math.round(ticks / 600_000_000);
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function formatDate(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

export function formatDateTime(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/// Parses "#/library/movies?q=x" into { path: ["library", "movies"], query: URLSearchParams }.
export function currentRoute() {
  const hash = location.hash.replace(/^#\/?/, "");
  const [path, query = ""] = hash.split("?");
  return { path: path.split("/").filter(Boolean), query: new URLSearchParams(query) };
}

export function navigate(path, query) {
  const search = query && [...query].length ? "?" + query.toString() : "";
  const target = "#/" + path.join("/") + search;
  if (location.hash !== target) location.hash = target;
}

function route() {
  const { path, query } = currentRoute();
  const section = path[0] || "channels";
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === section));
  if (cleanup) { cleanup(); cleanup = null; }
  if (section === "settings") {
    cleanup = renderSettings(view, query);
  } else if (section === "channels") {
    cleanup = renderChannels(view, path.slice(1), query);
  } else if (section === "collections") {
    cleanup = renderCollections(view, path.slice(1), query);
  } else if (section === "guide") {
    cleanup = renderGuide(view, query);
  } else {
    cleanup = renderLibrary(view, path.slice(1), query);
  }
}

export function formatTime(iso, timeZone) {
  const date = new Date(iso);
  return date.toLocaleTimeString(undefined, { timeZone, hour: "numeric", minute: "2-digit" });
}

document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeDrawer(); });
document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
window.addEventListener("beforeunload", (event) => { if (hasUnsavedChannels() || hasUnsavedCollections() || hasUnsavedSettings()) event.preventDefault(); });
window.addEventListener("hashchange", route);
route();
