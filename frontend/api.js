import { API_BASE_URL, CONFIGURATION_ERROR } from "./config.js";

const TOKEN_KEY = "global_messenger_access_token";
const REFRESH_EXEMPT_PATHS = new Set([
  "/auth/login",
  "/auth/register",
  "/auth/refresh",
  "/auth/forgot-password",
  "/auth/reset-password",
]);

let refreshPromise = null;

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function getToken() {
  return localStorage.getItem(TOKEN_KEY);
}

export function saveToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

export async function refreshAccessToken() {
  if (CONFIGURATION_ERROR) {
    return null;
  }
  if (refreshPromise) {
    return refreshPromise;
  }

  refreshPromise = (async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        credentials: "include",
      });
      if (!response.ok) {
        clearToken();
        return null;
      }
      const data = await response.json();
      if (!data?.access_token) {
        clearToken();
        return null;
      }
      saveToken(data.access_token);
      return data.access_token;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();

  return refreshPromise;
}

function getErrorMessage(payload, status) {
  if (typeof payload?.detail === "string") {
    return payload.detail;
  }
  if (Array.isArray(payload?.detail)) {
    return payload.detail.map((item) => item.msg).join(", ");
  }
  return `Request failed (${status}).`;
}

async function request(path, options = {}) {
  if (CONFIGURATION_ERROR) {
    throw new Error(CONFIGURATION_ERROR);
  }
  const { _retried = false, responseType, ...fetchOptions } = options;
  const headers = new Headers(fetchOptions.headers || {});
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let body = fetchOptions.body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...fetchOptions,
      credentials: "include",
      headers,
      body,
    });
  } catch {
    throw new Error("Cannot reach the server. Check that the backend is running.");
  }

  if (!response.ok) {
    if (
      response.status === 401 &&
      !_retried &&
      !REFRESH_EXEMPT_PATHS.has(path)
    ) {
      const refreshedToken = await refreshAccessToken();
      if (refreshedToken) {
        return request(path, { ...options, _retried: true });
      }
    }

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    if (
      response.status === 401 &&
      !REFRESH_EXEMPT_PATHS.has(path)
    ) {
      clearToken();
      window.dispatchEvent(new Event("gm:unauthorized"));
    }
    throw new ApiError(getErrorMessage(payload, response.status), response.status);
  }

  if (responseType === "blob") {
    return {
      blob: await response.blob(),
      contentDisposition: response.headers.get("Content-Disposition") || "",
    };
  }
  if (response.status === 204) {
    return null;
  }
  return response.json();
}

export function api(path, options = {}) {
  return request(path, options);
}
