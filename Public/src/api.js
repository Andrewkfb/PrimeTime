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
  library: () => request("GET", "/api/library"),
  testConnection: () => request("GET", "/api/library/test"),
  syncStatus: () => request("GET", "/api/library/sync"),
  startSync: () => request("POST", "/api/library/sync"),
  recheck: () => request("POST", "/api/library/recheck"),
  items: (params) => request("GET", "/api/library/items?" + new URLSearchParams(params)),
  item: (id) => request("GET", `/api/library/items/${id}`),
  group: (id) => request("GET", `/api/library/groups/${id}`),
};
