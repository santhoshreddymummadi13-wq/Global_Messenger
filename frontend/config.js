// Set these values when the API is hosted somewhere other than localhost.
const configured = window.GLOBAL_MESSENGER_CONFIG || {};
const localHosts = new Set(["localhost", "127.0.0.1", "::1"]);
const localApi = localHosts.has(window.location.hostname)
  ? "http://127.0.0.1:8000"
  : "";

export const API_BASE_URL = (
  configured.apiBaseUrl || localApi
).replace(/\/+$/, "");

export const WS_BASE_URL = (
  configured.websocketBaseUrl || API_BASE_URL.replace(/^http/, "ws")
).replace(/\/+$/, "");

export const CONFIGURATION_ERROR = !API_BASE_URL
  ? "Set apiBaseUrl in runtime-config.js to your public HTTPS API URL."
  : (window.location.protocol === "https:" &&
      (!API_BASE_URL.startsWith("https://") || !WS_BASE_URL.startsWith("wss://"))
    ? "Public deployments must use an https:// API URL and a wss:// WebSocket URL."
    : "");

export const HISTORY_PAGE_SIZE = 100;
export const SUPPORTED_REACTIONS = ["👍", "❤️", "😂", "😮", "😢", "🔥"];
