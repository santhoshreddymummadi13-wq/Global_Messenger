import { api, ApiError, clearToken, getToken } from "./api.js";
import { mountAuth } from "./auth-view.js";
import { mountChat } from "./chat.js";
import { CONFIGURATION_ERROR } from "./config.js";

const root = document.getElementById("app");
let disposeChat = null;
const resetHashPrefix = "#reset-password?";
const hasResetLink = window.location.hash.startsWith(resetHashPrefix);
const resetToken = hasResetLink
  ? new URLSearchParams(window.location.hash.slice(resetHashPrefix.length)).get("token")
  : null;
if (hasResetLink) {
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
}

function showAuth(notice = "", recoveryToken = null) {
  disposeChat?.();
  disposeChat = null;
  mountAuth(root, notice, showChat, recoveryToken);
}

async function showChat() {
  try {
    const user = await api("/auth/me");
    disposeChat?.();
    disposeChat = mountChat(root, user, () => {
      clearToken();
      showAuth("You have signed out.");
    }, (cleanupWarning) => {
      clearToken();
      showAuth(cleanupWarning || "Your account has been deleted.");
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      clearToken();
    }
    showAuth(error.message);
  }
}

window.addEventListener("gm:unauthorized", () => {
  clearToken();
  showAuth("Your session expired. Please sign in again.");
});

if (CONFIGURATION_ERROR) {
  showAuth(CONFIGURATION_ERROR);
} else if (hasResetLink) {
  clearToken();
  showAuth(
    resetToken
      ? "Reset your password using the link below."
      : "This password reset link is invalid or incomplete.",
    resetToken,
  );
} else if (getToken()) {
  showChat();
} else {
  showAuth();
}
