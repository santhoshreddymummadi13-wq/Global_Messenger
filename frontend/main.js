import { api, ApiError, clearToken, getToken } from "./api.js";
import { mountAuth } from "./auth-view.js";
import { mountChat } from "./chat.js";
import { CONFIGURATION_ERROR } from "./config.js";

const root = document.getElementById("app");
let disposeChat = null;

function showAuth(notice = "") {
  disposeChat?.();
  disposeChat = null;
  mountAuth(root, notice, showChat);
}

async function showChat() {
  try {
    const user = await api("/auth/me");
    disposeChat?.();
    disposeChat = mountChat(root, user, () => {
      clearToken();
      showAuth("You have signed out.");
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
} else if (getToken()) {
  showChat();
} else {
  showAuth();
}
