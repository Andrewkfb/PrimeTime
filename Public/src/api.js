// fetch wrappers for the admin API.

export class APIError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// Mutating setup calls must carry this header or the server refuses them.
const SETUP_HEADERS = { "X-PrimeTime-Setup": "1" };

async function request(method, path, body, extraHeaders) {
  const options = { method, headers: { Accept: "application/json", ...extraHeaders } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    throw new APIError(response.status, data?.error?.message || `Request failed (${response.status})`);
  }
  return data;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// After a setup change the server reloads itself on the same port; requests fail briefly.
// Waits a moment (the old process may still answer), then polls /health until it says "ok".
async function waitForServer({ initialDelay = 1200, interval = 700, timeout = 30000 } = {}) {
  const deadline = Date.now() + timeout;
  await sleep(initialDelay);
  while (true) {
    try {
      const response = await fetch("/health", { headers: { Accept: "application/json" }, cache: "no-store" });
      if (response.ok && (await response.json())?.status === "ok") return;
    } catch { /* expected while the server reloads */ }
    if (Date.now() >= deadline) throw new Error("PrimeTime is taking longer than expected to restart. Reload this page in a minute.");
    await sleep(interval);
  }
}

export const api = {
  setup: () => request("GET", "/api/setup"),
  jellyfinViewing: () => request("GET", "/api/setup/jellyfin-live-tv"),
  jellyfinConnection: () => request("GET", "/api/setup/jellyfin"),
  connectJellyfin: (body) => request("POST", "/api/setup/jellyfin", body, SETUP_HEADERS),
  jellyfinUsers: () => request("GET", "/api/setup/jellyfin/users"),
  setViewer: (body) => request("POST", "/api/setup/jellyfin/viewer", body, SETUP_HEADERS),
  disconnectJellyfin: () => request("DELETE", "/api/setup/jellyfin", undefined, SETUP_HEADERS),
  waitForServer,
  publication: (id) => request("GET", `/api/collections/${id}/publication`),
  publishCollection: (id, enabled) => request("PUT", `/api/collections/${id}/publication`, { enabled }),
  systemStatus: () => request("GET", "/api/system/status"),
  operationLogs: (limit = 200) => request("GET", `/api/system/logs?limit=${limit}`),
  recentBatches: () => request("GET", "/api/library/batches"),
  revertBatch: (id) => request("POST", `/api/library/batches/${encodeURIComponent(id)}/revert`),
  library: () => request("GET", "/api/library"),
  testConnection: () => request("GET", "/api/library/test"),
  syncStatus: () => request("GET", "/api/library/sync"),
  startSync: () => request("POST", "/api/library/sync"),
  recheck: () => request("POST", "/api/library/recheck"),
  items: (params) => request("GET", "/api/library/items?" + new URLSearchParams(params)),
  item: (id) => request("GET", `/api/library/items/${id}`),
  group: (id) => request("GET", `/api/library/groups/${id}`),
  search: (params) => request("GET", "/api/library/search?" + new URLSearchParams(params)),

  channels: () => request("GET", "/api/channels"),
  channelLineup: () => request("GET", "/api/channels/lineup"),
  nextChannelNumber: () => request("GET", "/api/channels/next-number"),
  channel: (id) => request("GET", `/api/channels/${id}`),
  createChannel: (draft) => request("POST", "/api/channels", draft),
  saveChannel: (id, draft) => request("PUT", `/api/channels/${id}`, draft),
  liveStatus: (id) => request("GET", `/api/channels/${id}/live`),
  deleteChannel: (id) => request("DELETE", `/api/channels/${id}`),
  duplicateChannel: (id) => request("POST", `/api/channels/${id}/duplicate`),
  upNext: (id) => request("GET", `/api/channels/${id}/upnext?count=10`),
  preview: (body) => request("POST", "/api/channels/preview", body),
  timeline: (body) => request("POST", "/api/channels/timeline", body),
  uploadLogo: async (id, file) => {
    const response = await fetch(`/api/channels/${id}/logo`, { method: "PUT", headers: { "Content-Type": file.type }, body: file });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new APIError(response.status, data?.error?.message || "Upload failed");
    return data;
  },
  removeLogo: (id) => request("DELETE", `/api/channels/${id}/logo`),
  groups: () => request("GET", "/api/channel-groups"),
  createGroup: (name) => request("POST", "/api/channel-groups", { name }),
  renameGroup: (id, name) => request("PUT", `/api/channel-groups/${id}`, { name }),
  deleteGroup: (id) => request("DELETE", `/api/channel-groups/${id}`),
  renumber: (body) => request("POST", "/api/channels/renumber", body),
  guide: (params) => request("GET", "/api/guide?" + new URLSearchParams(params)),
  playout: () => request("GET", "/api/playout"),
  liveSettings: () => request("GET", "/api/settings/live"),
  saveLiveSettings: (settings) => request("PUT", "/api/settings/live", settings),
  appleTV: () => request("GET", "/api/settings/appletv"),
  saveAppleTV: (settings) => request("PUT", "/api/settings/appletv", settings),
  transitionClips: () => request("GET", "/api/settings/transition-clips"),
  fillerFolders: () => request("GET", "/api/library/filler-folders"),
  fillerClips: (folder = "", q = "") => request("GET", "/api/library/filler-clips?" + new URLSearchParams({ folder, q })),
  logoSuggestions: (id) => request("GET", `/api/channels/${id}/logo-suggestions`),

  ruleFields: () => request("GET", "/api/rules/fields"),
  ruleSuggestions: (field, q = "") => request("GET", "/api/rules/suggestions?" + new URLSearchParams(q ? { field, q } : { field })),
  rulePreview: (rule, types, limit) => request("POST", "/api/rules/preview", { rule, types, limit }),

  collections: () => request("GET", "/api/collections"),
  collection: (id) => request("GET", `/api/collections/${id}`),
  createCollection: (draft) => request("POST", "/api/collections", draft),
  saveCollection: (id, draft) => request("PUT", `/api/collections/${id}`, draft),
  previewCollection: (id, draft) => request("POST", "/api/collections/preview", { id, draft }),
  deleteCollection: (id) => request("DELETE", `/api/collections/${id}`),
  duplicateCollection: (id) => request("POST", `/api/collections/${id}/duplicate`),
  importJellyfinCollections: (ids) => request("POST", "/api/collections/from-jellyfin", { ids }),
  jellyfinCollection: (id) => request("GET", `/api/jellyfin-collections/${id}`),
  channelFromCollection: (id, kind) => request("POST", `/api/collections/${id}/channel`, { kind }),
  uploadCollectionImage: async (id, file) => {
    const response = await fetch(`/api/collections/${id}/image`, { method: "PUT", headers: { "Content-Type": file.type }, body: file });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new APIError(response.status, data?.error?.message || "Upload failed");
    return data;
  },
  removeCollectionImage: (id) => request("DELETE", `/api/collections/${id}/image`),

  batch: (itemIDs, edits, apply) => request("POST", "/api/library/batch", { itemIDs, edits, apply }),
};
