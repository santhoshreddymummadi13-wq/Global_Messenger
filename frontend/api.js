import { API_BASE_URL, CONFIGURATION_ERROR } from "./config.js";

const TOKEN_KEY = "global_messenger_access_token";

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
  const headers = new Headers(options.headers || {});
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let body = options.body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers,
      body,
    });
  } catch {
    throw new Error("Cannot reach the server. Check that the backend is running.");
  }

  if (!response.ok) {
    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    if (
      response.status === 401 &&
      token &&
      path !== "/auth/login" &&
      path !== "/auth/register"
    ) {
      window.dispatchEvent(new Event("gm:unauthorized"));
    }
    throw new ApiError(getErrorMessage(payload, response.status), response.status);
  }

  if (options.responseType === "blob") {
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

