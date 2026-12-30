# Global Messenger

Global Messenger is a real-time messaging application built with FastAPI, PostgreSQL (Neon), WebSockets, Redis, RabbitMQ, Celery, and a dependency-free HTML/CSS/JavaScript frontend.

## Project Architecture

The application separates synchronous API handling, rate limiting, persistent storage, and asynchronous real-time message fan-out across dedicated services:

```text
Browser (HTML/CSS/JS via Nginx)
  ├── REST API & WebSockets ──> FastAPI Backend (Uvicorn)
  │                               ├── PostgreSQL (Neon)  -> Users, conversations, messages, outbox
  │                               ├── Redis              -> Atomic rate-limit counters
  │                               └── /internal/message-delivery (token-protected)
  │
  └── Async Delivery Pipeline:
        FastAPI writes message + outbox row in one PostgreSQL transaction
          ──> Outbox Publisher polls outbox table and sends Celery task to RabbitMQ
          ──> RabbitMQ durable queue (message_delivery + message_delivery.dead DLQ)
          ──> Celery Worker consumes task and POSTs to FastAPI /internal/message-delivery
          ──> FastAPI delivers message.created event to connected WebSocket clients
```

### Component Roles

- **Frontend (`frontend`)**: Static HTML/CSS/JS app served by Nginx inside Docker (or Cloudflare Pages in production). Uses JWT bearer authentication and WebSockets.
- **FastAPI Backend (`backend`)**: Handles authentication, user management, conversations, file attachments, WebSocket sessions, and `/internal/message-delivery`.
- **PostgreSQL (Neon)**: Primary source of truth for users, password reset tokens, sessions/refresh tokens, conversations, messages, reactions, receipts, attachments metadata, and `message_outbox_events`.
- **Redis (`redis`)**: Stores shared, atomic API rate-limiting counters (via a Lua script), cross-instance online presence sets, and asynchronous Redis Pub/Sub channels (`global_messenger:pubsub:conversation:*` and `global_messenger:pubsub:control`) for multi-instance WebSocket delivery.
- **RabbitMQ (`rabbitmq`)**: Durable message broker for Celery background tasks, with dead-letter routing (`message_delivery.dead`).
- **Outbox Publisher (`outbox-publisher`)**: Polls pending `message_outbox_events` in PostgreSQL and publishes Celery tasks to RabbitMQ with exponential backoff.
- **Celery Worker (`celery-worker`)**: Processes `deliver_message_event` tasks using RabbitMQ as its broker (`CELERY_BROKER_URL`) and notifies active WebSocket sessions via the backend internal endpoint.

## Complete Project Workflow

1. **Authentication, Refresh Token Rotation & User Management**:
   - Users register (`POST /auth/register`), sign in (`POST /auth/login`), refresh tokens (`POST /auth/refresh`), manage active sessions (`GET /auth/sessions`, `DELETE /auth/sessions/{session_id}`), sign out of one or all devices (`POST /auth/logout`, `POST /auth/logout-all`), change/reset passwords, update profiles, and deactivate accounts.
   - Passwords are hashed with Argon2 (existing bcrypt hashes are accepted and upgraded automatically on login).
   - Access tokens are short-lived (`ACCESS_TOKEN_EXPIRE_MINUTES=15`) and bound to a session (`sid`) and `token_version` (`tv`). Refresh tokens (`REFRESH_TOKEN_EXPIRE_DAYS=7`) are stored hashed (SHA-256) in PostgreSQL, rotated atomically on every `/auth/refresh` call, and delivered via `HttpOnly` cookies (never stored in browser `localStorage`). Reusing a rotated refresh token revokes the entire session family.
2. **Redis Rate Limiting**:
   - Requests to sensitive endpoints pass through a FastAPI dependency backed by Redis.
   - A Lua script atomically increments the request counter and sets/verifies its expiration window (`INCR` + `EXPIRE` + `TTL`), preventing race conditions under concurrent traffic.
   - Exceeding a limit returns **HTTP 429** with `Retry-After` and `X-RateLimit-*` headers.
   - If `REDIS_URL` is unset or Redis is temporarily unreachable, the backend logs a sanitized warning and fails open by default (`RATE_LIMIT_FAIL_OPEN=true`) so normal traffic is not blocked by a cache outage.
3. **Messaging & Reliable Delivery (RabbitMQ + Celery)**:
   - When `MESSAGE_DELIVERY_ENABLED=true`, sending a text message or attachment writes the `Message`, `MessageReceipt` rows, and a `MessageOutboxEvent` row inside a **single PostgreSQL transaction**.
   - `outbox-publisher` reads unpublished outbox rows (keeping per-conversation order) and dispatches `backend.app.tasks.message_tasks.deliver_message_event` to RabbitMQ.
   - `celery-worker` executes the task with late acknowledgements (`task_acks_late=True`), retries temporary errors with exponential backoff, and routes permanent failures to `message_delivery.dead`.
   - The worker calls `POST /internal/message-delivery` with `X-Internal-Token`; FastAPI fans out the `message.created` event via Redis Pub/Sub (or local connections if Pub/Sub is disabled) to connected recipient WebSockets. Offline recipients receive the message when they load conversation history.
4. **Multi-Instance Real-Time Fan-Out (Redis Pub/Sub)**:
   - Each FastAPI instance runs an async Redis Pub/Sub subscriber (`pubsub_manager` in `backend/app/services/pubsub_service.py`) managed by the FastAPI lifespan.
   - Message creation, edit, delete, emoji reactions, typing indicators, online/offline presence, and delivery/read receipts publish JSON events to `global_messenger:pubsub:conversation:{conversation_id}` (and membership/session disconnects publish to `global_messenger:pubsub:control`).
   - Each instance validates conversation membership before forwarding received events only to its locally connected WebSockets (skipping `exclude_connection_id` so originating sockets never receive duplicate events), and falls back safely to local delivery if Redis is unavailable.

## Redis Rate Limiting Configuration

All limits are configured through environment variables:

| Scope | Endpoint(s) | Keyed By | Default Limit | Env Variables |
| --- | --- | --- | --- | --- |
| Login | `POST /auth/login` | Client IP | 10 / 60s | `RATE_LIMIT_LOGIN_MAX_REQUESTS`, `RATE_LIMIT_LOGIN_WINDOW_SECONDS` |
| Registration | `POST /auth/register` | Client IP | 5 / 60s | `RATE_LIMIT_REGISTER_MAX_REQUESTS`, `RATE_LIMIT_REGISTER_WINDOW_SECONDS` |
| Password reset | `POST /auth/forgot-password`, `POST /auth/reset-password` | Client IP | 5 / 60s | `RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS`, `RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS` |
| User search | `GET /users/search` | User ID | 30 / 60s | `RATE_LIMIT_USER_SEARCH_MAX_REQUESTS`, `RATE_LIMIT_USER_SEARCH_WINDOW_SECONDS` |
| Message sending | `POST /conversations/{id}/messages`, `POST /conversations/{id}/messages/attachments`, WebSocket messages | User ID | 60 / 60s | `RATE_LIMIT_MESSAGE_SEND_MAX_REQUESTS`, `RATE_LIMIT_MESSAGE_SEND_WINDOW_SECONDS` |
| Token refresh | `POST /auth/refresh` | Client IP | 20 / 60s | `RATE_LIMIT_REFRESH_MAX_REQUESTS`, `RATE_LIMIT_REFRESH_WINDOW_SECONDS` |

Additional Redis/rate-limit variables:
- `REDIS_URL` (e.g. `redis://redis:6379/0` in Docker Compose, `redis://localhost:6379/0` locally)
- `RATE_LIMIT_ENABLED` (`true` by default)
- `RATE_LIMIT_FAIL_OPEN` (`true` by default; set `false` to return HTTP 503 if Redis is down)
- `REDIS_KEY_PREFIX` (`global_messenger:ratelimit` by default)
- `RATE_LIMIT_REDIS_TIMEOUT_SECONDS` (`1.0` by default)

## Docker Setup (Recommended)

Docker Compose runs all 6 services (`backend`, `frontend`, `redis`, `rabbitmq`, `celery-worker`, `outbox-publisher`) on a shared internal bridge network (`global-messenger`) while connecting to your Neon PostgreSQL database.

1. Create the root `.env` file from `.env.example` and fill in your secrets:

```powershell
Copy-Item .env.example .env
notepad .env
```

Generate random secrets with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

2. Validate, build, and start all services:

```powershell
docker compose config
docker compose build
docker compose up -d
```

3. Verify the running stack:

```powershell
docker compose ps
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/db-health
Invoke-RestMethod http://localhost:8000/redis-health
Invoke-WebRequest http://localhost:8080/health
docker compose exec redis redis-cli ping
docker compose exec rabbitmq rabbitmq-diagnostics -q ping
docker compose exec celery-worker celery -A backend.app.celery_app:celery_app inspect ping
```

Open the app at <http://localhost:8080>, FastAPI docs at <http://localhost:8000/docs>, and RabbitMQ management UI at <http://localhost:15672>.

4. View logs and stop services:

```powershell
docker compose logs -f backend redis rabbitmq celery-worker outbox-publisher frontend
docker compose down
```

## Local Setup (Without Docker)

```powershell
Copy-Item backend\.env.example backend\.env
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload
```

Serve the frontend in another terminal:

```powershell
Set-Location frontend
python -m http.server 5500 --bind 127.0.0.1
```

Open `http://127.0.0.1:5500`. Configure `DATABASE_URL`, `JWT_SECRET_KEY`, `FRONTEND_ORIGINS`, `REDIS_URL`, and optional SMTP variables in `backend/.env`. Keep `.env` files out of Git.

## Database Migrations

Apply additive SQL migrations in order when updating an existing PostgreSQL database:

1. `backend/migrations/0001_password_reset_tokens.sql`
2. `backend/migrations/0002_message_delivery_outbox.sql`
3. `backend/migrations/0003_user_management.sql`
4. `backend/migrations/0004_refresh_token_sessions.sql`

These migrations are additive and do not drop or overwrite existing tables or data.

## User-Management APIs

- `POST /auth/register`
- `POST /auth/login`
- `POST /auth/refresh`
- `POST /auth/logout`
- `POST /auth/logout-all`
- `GET /auth/sessions`
- `DELETE /auth/sessions/{session_id}`
- `POST /auth/change-password`
- `POST /auth/forgot-password`
- `POST /auth/reset-password`
- `DELETE /auth/account`
- `GET /auth/me`
- `GET /api/v1/check-username/{username}`
- `GET /api/v1/check-email/{email}`
- `GET /users/me`
- `PATCH /users/me`
- `GET /users/{user_id}`
- `PATCH /users/{user_id}`
- `GET /users`
- `POST /users/{user_id}/deactivate`
- `GET /users/search`
- `GET /users/{user_id}/status`

## Tests & Verification

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m compileall -q backend
.\.venv\Scripts\python.exe -m black --check backend
.\.venv\Scripts\python.exe -m isort --check-only backend
.\.venv\Scripts\python.exe -m flake8 backend
.\.venv\Scripts\python.exe -m pylint backend/app --reports=n
.\.venv\Scripts\python.exe -m mypy backend/app
.\.venv\Scripts\python.exe -m bandit -r backend/app -c pyproject.toml
.\.venv\Scripts\python.exe -m pip_audit -r backend/requirements.txt
.\.venv\Scripts\python.exe -m pytest backend/tests -v --tb=short
Set-Location frontend
npm test
```

## CI/CD Pipeline

GitHub Actions (`.github/workflows/ci.yml`) runs on every push to `main` and every pull request targeting `main` across five jobs: `code-quality` (Black, isort, Flake8, Pylint, Mypy), `security` (Bandit, pip-audit), `backend-tests` (Python syntax + pytest with JUnit summary), `frontend-tests` (Node syntax check + `npm test`), and `docker-validation` (`docker compose config --quiet`). Render (`render.yaml`) and Cloudflare Pages auto-deploy from `main` directly without duplicating deploy steps in CI.

## Troubleshooting

- **Docker build fails on `requirements.txt`**: Ensure `backend/requirements.txt` is UTF-8 encoded (no UTF-16 conversion) and `docker compose build --no-cache` is run after dependency edits.
- **`/redis-health` returns 503**: Confirm the `redis` container is healthy (`docker compose ps`) and `REDIS_URL` in root `.env` points to `redis://redis:6379/0` inside Compose.
- **Celery worker fails to connect**: Verify `RABBITMQ_DEFAULT_USER`, `RABBITMQ_DEFAULT_PASS`, and `CELERY_BROKER_URL` match in root `.env`, and check `docker compose logs rabbitmq celery-worker`.
- **Outbox events stay unpublished**: Check `docker compose logs outbox-publisher` for database or RabbitMQ connection errors and confirm `0002_message_delivery_outbox.sql` has been applied to Neon.
- **Port 8000 or 8080 already in use**: Stop any local `uvicorn` or `http.server` processes before running `docker compose up -d`.
