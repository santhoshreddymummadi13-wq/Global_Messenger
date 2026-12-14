# Global Messenger frontend

This is a dependency-free browser frontend using native HTML, CSS, and JavaScript modules. It uses the existing FastAPI API and WebSocket endpoint.

## Run locally

Start the backend from the project root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload
```

In another PowerShell window, serve the frontend:

```powershell
Set-Location frontend
python -m http.server 5500 --bind 127.0.0.1
```

Open <http://127.0.0.1:5500>. Do not open `index.html` directly as a `file://` URL.

The backend must be reachable at `http://127.0.0.1:8000` for local development. For public hosting, set `apiBaseUrl` and optionally `websocketBaseUrl` in `runtime-config.js` to the public API URLs; use `https://` and `wss://`. The backend CORS configuration defaults to the two local origins `http://127.0.0.1:5500` and `http://localhost:5500`. Set the comma-separated `FRONTEND_ORIGINS` environment variable to your deployed frontend origin(s) in production.

## Included

- Account registration, login, logout, password recovery, profile management,
  username/email availability feedback, password changes, and soft account deactivation
  with the existing JWT APIs. Password recovery requires the backend SMTP and
  `FRONTEND_BASE_URL` settings described in the deployment guide.
- Direct conversations, groups, member management, user search, and online status.
- Conversation history, replies, message editing and soft deletion, reactions, and attachment upload/download with image previews.
- Authenticated WebSocket messaging, reconnection, presence and typing events, and delivery/read receipts.
- Responsive sidebar and chat layout for desktop and mobile browsers.

## Frontend tests

The frontend has no runtime dependencies. With Node.js installed, run
`npm test` from this directory to test token clearing on sign out.

The access token is kept in browser `localStorage` because the current backend returns a bearer token rather than an HTTP-only cookie. Keep the frontend and API on HTTPS in production; do not share browser storage or logs containing tokens.
