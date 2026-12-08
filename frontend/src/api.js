// Thin client for the staff API. The server session token lives in memory only.
let token = null;

export function setToken(value) {
  token = value;
}

export function getToken() {
  return token;
}

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail?.message ?? "Request failed");
    this.status = status;
    this.detail = detail ?? {};
  }
}

export async function api(path, { method = "GET", body } = {}) {
  const response = await fetch(path, {
    method,
    headers: {
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, data.detail);
  return data;
}
