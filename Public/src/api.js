// fetch wrappers for the admin API.

export class APIError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function request(method, path, body) {
  const options = { method, headers: { Accept: "application/json" } };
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

export const api = {
  setup: () => request("GET", "/api/setup"),
  publication: (id) => request("GET", `/api/collections/${id}/publication`),
  publishCollection: (id, enabled) => request("PUT", `/api/collections/${id}/publication`, { enabled }),
  systemStatus: () => request("GET", "/api/system/status"),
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
  channel: (id) => request("GET", `/api/channels/${id}`),
  createChannel: (draft) => request("POST", "/api/channels", draft),
  saveChannel: (id, draft) => request("PUT", `/api/channels/${id}`, draft),
  liveStatus: (id) => request("GET", `/api/channels/${id}/live`),
  deleteChannel: (id) => request("DELETE", `/api/channels/${id}`),
  duplicateChannel: (id) => request("POST", `/api/channels/${id}/duplicate`),
  upNext: (id) => request("GET", `/api/channels/${id}/upnext?count=10`),
  preview: (body) => request("POST", "/api/channels/preview", body),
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
  ruleSuggestions: (field) => request("GET", "/api/rules/suggestions?" + new URLSearchParams({ field })),
  rulePreview: (rule, types, limit) => request("POST", "/api/rules/preview", { rule, types, limit }),

  collections: () => request("GET", "/api/collections"),
  collection: (id) => request("GET", `/api/collections/${id}`),
  createCollection: (draft) => request("POST", "/api/collections", draft),
  saveCollection: (id, draft) => request("PUT", `/api/collections/${id}`, draft),
  previewCollection: (id, draft) => request("POST", "/api/collections/preview", { id, draft }),
  deleteCollection: (id) => request("DELETE", `/api/collections/${id}`),
  duplicateCollection: (id) => request("POST", `/api/collections/${id}/duplicate`),
  copyJellyfinCollection: (id) => request("POST", `/api/collections/from-jellyfin/${id}`),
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
