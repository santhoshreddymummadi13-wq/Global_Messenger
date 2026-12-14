import { getToken, refreshAccessToken } from "./api.js";
import { WS_BASE_URL } from "./config.js";

export class ConversationSocket {
  constructor(conversationId, handlers) {
    this.conversationId = conversationId;
    this.handlers = handlers;
    this.socket = null;
    this.disposed = false;
    this.authenticated = false;
    this.retryCount = 0;
    this.retryTimer = null;
    this.refreshAttempted = false;
  }

  connect() {
    if (this.disposed) {
      return;
    }
    const socket = new WebSocket(
      `${WS_BASE_URL}/conversations/${this.conversationId}/ws`,
    );
    this.socket = socket;
    this.authenticated = false;

    socket.addEventListener("open", () => {
      const token = getToken();
      if (!token) {
        this.close();
        return;
      }
      socket.send(JSON.stringify({ type: "auth", token }));
    });

    socket.addEventListener("message", (event) => {
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch {
        this.handlers.onError?.("The server sent an unreadable event.");
        return;
      }
      if (payload.type === "connected") {
        this.authenticated = true;
        this.retryCount = 0;
        this.refreshAttempted = false;
        this.handlers.onConnected?.();
      }
      this.handlers.onEvent?.(payload);
    });

    socket.addEventListener("close", (event) => {
      if (this.socket !== socket || this.disposed) {
        return;
      }
      this.authenticated = false;
      this.handlers.onDisconnected?.(event);
      if (event.code === 1008) {
        if (event.reason === "Invalid or expired token" && !this.refreshAttempted) {
          this.refreshAttempted = true;
          refreshAccessToken().then((newToken) => {
            if (this.disposed) {
              return;
            }
            if (newToken) {
              this.connect();
            } else {
              this.disposed = true;
              window.dispatchEvent(new Event("gm:unauthorized"));
            }
          });
          return;
        }
        this.disposed = true;
        if (event.reason === "Invalid or expired token") {
          window.dispatchEvent(new Event("gm:unauthorized"));
        } else if (event.reason) {
          this.handlers.onError?.(event.reason);
        }
        return;
      }
      const delay = Math.min(1000 * (2 ** this.retryCount), 15000);
      this.retryCount += 1;
      this.retryTimer = window.setTimeout(() => this.connect(), delay);
    });

    socket.addEventListener("error", () => {
      this.handlers.onError?.("The real-time connection encountered an error.");
    });
  }

  send(payload) {
    if (!this.authenticated || this.socket?.readyState !== WebSocket.OPEN) {
      return false;
    }
    this.socket.send(JSON.stringify(payload));
    return true;
  }

  close() {
    this.disposed = true;
    window.clearTimeout(this.retryTimer);
    this.socket?.close(1000, "Conversation changed");
  }
}
