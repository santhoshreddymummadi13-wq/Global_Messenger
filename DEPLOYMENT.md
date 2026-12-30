# Global Messenger: production deployment

This prepares the existing FastAPI/PostgreSQL application for hosting. It does not create hosting accounts, deploy services, or copy data. Keep the local project and database as a backup until the hosted service has been checked.

## Recommended beginner setup

| Component | Recommendation | Why |
| --- | --- | --- |
| Frontend | Cloudflare Pages | Static HTML/CSS/JavaScript served through a global CDN with HTTPS. |
| FastAPI and WebSockets | Render paid Python Web Service | Supports inbound WebSockets and a persistent disk for the app's current file-storage implementation. |
| PostgreSQL | Render Postgres in the same region as the API | Private service-to-database connectivity and managed PostgreSQL backups on paid plans. |

For an initial public launch, use **one API instance**. The WebSocket/presence manager is currently process-local, and attachments are stored on a local filesystem. Horizontal scaling requires shared WebSocket coordination (Redis/pub-sub) and shared object storage (for example, S3-compatible storage).

Render's Free web services can sleep after 15 minutes without traffic and lose local files when they sleep or redeploy; its Free Postgres databases expire after 30 days. They are suitable for demos, not this messaging app's production data. The Render template uses a paid service plan and a persistent disk. Cloudflare Pages can host the static frontend on its Free plan. Check current prices before creating resources: Render's current listed starting plans are about $7/month for the web service and $6/month for the smallest Postgres compute, plus storage; the 1 GB disk is billed separately. Prices and plan names can change.

Neon is an alternative managed PostgreSQL provider if you prefer separating the database from Render. Its Free plan currently includes 1 GB/project but suspends compute after inactivity and does not include scheduled snapshots. For an always-available production database, compare its paid Launch plan and recovery options before choosing it.

## Files prepared

- `render.yaml` defines the API start/build commands, `/db-health` health check, production environment flags, one instance, a persistent attachment disk, and prompts for secrets/URLs. It does not create a database or deploy anything by itself.
- `backend/.env.example` documents local settings without credentials.
- `backend/Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml`, and `.dockerignore` support full container builds. Compose runs six services (`backend`, `frontend`, `redis`, `rabbitmq`, `celery-worker`, and `outbox-publisher`) on a shared internal `global-messenger` bridge network while connecting to the existing Neon PostgreSQL database; it does not create a local database container.
- The root `.env.example` is a Docker Compose template (including `REDIS_URL`, `RATE_LIMIT_*`, RabbitMQ, Celery, and Neon variables). Keep the root `.env` private; it is separate from `backend/.env` used when running the Python backend outside Docker.
- The frontend image generates `runtime-config.js` from container environment variables at startup. This only changes the image filesystem; the tracked `frontend/runtime-config.js` remains the Render/Cloudflare configuration.
- `backend/app/database.py` accepts the standard `postgresql://` URL that providers commonly expose and selects the installed psycopg driver. In production it rejects loopback database hosts and adds `sslmode=require` if the provider URL does not already specify SSL.
- `DATABASE_AUTO_CREATE` preserves local development behavior but defaults to `false` in production. Account recovery and reliable message delivery use additive SQL migrations at `backend/migrations/0001_password_reset_tokens.sql` and `backend/migrations/0002_message_delivery_outbox.sql`; apply the required migrations before enabling their features. Back up the database first and do not use table-dropping migrations.
- `ATTACHMENTS_DIRECTORY` lets the existing attachment service write to the Render disk instead of the ephemeral app directory.
- `frontend/runtime-config.js` is the public, non-secret frontend configuration. The production API and WSS URLs are intentionally not committed.

## Run locally with Docker Compose

This setup runs all six services — the FastAPI backend, static Nginx frontend, Redis (for atomic rate limiting), RabbitMQ (message broker), a Celery worker, and the transactional-outbox dispatcher — while connecting directly to Neon PostgreSQL. It does not start PostgreSQL or alter Render/Cloudflare deployments.

1. Copy the Docker template to a root `.env` and edit it. Do not copy it over `backend/.env`:

```powershell
Copy-Item .env.example .env
notepad .env
```

Set `DATABASE_URL` to the Neon connection URL for `global_messenger_db` (include `sslmode=require`), set `JWT_SECRET_KEY` to a new random secret of at least 32 bytes, keep `REDIS_URL=redis://redis:6379/0` (with optional `RATE_LIMIT_*` overrides), and replace the RabbitMQ password and internal delivery token placeholders. `CELERY_BROKER_URL` must use the same RabbitMQ username/password as `RABBITMQ_DEFAULT_USER` and `RABBITMQ_DEFAULT_PASS` (Celery continues using RabbitMQ as its broker, while Redis is dedicated to API rate limiting). URL-encode credentials if they contain reserved URL characters. Generate URL-safe values with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Use separate generated values for `JWT_SECRET_KEY`, `RABBITMQ_DEFAULT_PASS`, and `INTERNAL_DELIVERY_TOKEN`. The template defaults to `DATABASE_AUTO_CREATE=false` to avoid automatic schema changes to the existing database. Apply `backend/migrations/0001_password_reset_tokens.sql`, `backend/migrations/0002_message_delivery_outbox.sql`, `backend/migrations/0003_user_management.sql`, and `backend/migrations/0004_refresh_token_sessions.sql` before starting the full stack. Apply migrations yourself with a PostgreSQL client; Compose does not run migrations. Use a direct, unpooled Neon connection for that separate migration step; keep the existing application connection URL in `DATABASE_URL`.

2. Validate, build, and start the containers:

```powershell
docker compose config
docker compose build
docker compose up -d
```

Open the frontend at <http://localhost:8080>. The API is published at <http://localhost:8000>. RabbitMQ's management UI is at <http://localhost:15672> and is bound to the local machine only. Redis runs internally on the `global-messenger` Docker network without exposing port 6379 to the host. The browser-facing API and WebSocket URLs intentionally use `localhost`, not the Compose service name `backend`: those requests originate in the user's browser. The backend CORS/WebSocket origin allowlist defaults to `http://localhost:8080` and `http://127.0.0.1:8080`.

The backend runs as a non-root `app` user. Uploaded files, RabbitMQ messages/queue definitions, and Redis AOF rate-limit state are stored in named `attachment-data`, `rabbitmq-data`, and `redis-data` volumes so they survive container replacement. The backend health check verifies the API process, `/redis-health` checks Redis connectivity, the frontend health check verifies Nginx, Redis uses `redis-cli ping`, RabbitMQ uses `rabbitmq-diagnostics -q ping`, and the Celery worker health check uses `inspect ping`.

3. Check container status and health:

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

`/health` checks the API process; `/db-health` checks its Neon connection; `/redis-health` checks Redis connectivity. Note that if Redis becomes unavailable later, `/health` remains healthy and rate limiting fails open by default (`RATE_LIMIT_FAIL_OPEN=true`) so users are not locked out by a Redis outage. FastAPI's interactive API documentation is available at <http://localhost:8000/docs>. In RabbitMQ management, confirm the durable `message_delivery` queue exists; permanently failed Celery deliveries are routed to `message_delivery.dead`.

4. Test an authenticated API request using an existing account:

```powershell
$body = @{ identifier = "YOUR_USERNAME_OR_EMAIL"; password = "YOUR_PASSWORD" } | ConvertTo-Json
$login = Invoke-RestMethod -Uri http://localhost:8000/auth/login -Method Post -ContentType "application/json" -Body $body
$token = $login.access_token
Invoke-RestMethod -Uri http://localhost:8000/auth/me -Headers @{ Authorization = "Bearer $token" }
```

5. Test WebSockets end to end: open <http://localhost:8080> in two browser sessions, sign in as users who share a conversation, and open that conversation in both sessions. In Developer Tools → Network → WS, confirm `/conversations/{conversation_id}/ws` connects with status `101`; then send a message and confirm it appears in the other session with live updates.

View logs with:

```powershell
docker compose logs -f backend redis celery-worker outbox-publisher rabbitmq frontend
```

Stop and remove the containers with:

```powershell
docker compose down
```

`docker compose down` keeps the named attachment volume. Do not add `-v` unless you intentionally want to delete uploaded files. The root `.env` is not included in either image; do not commit it. If you change the frontend host port, update its `FRONTEND_ORIGINS`, `FRONTEND_BASE_URL`, and frontend API/WebSocket URLs in `.env` to match.

### Reliable message delivery flow

With `MESSAGE_DELIVERY_ENABLED=true` (set by Compose), each text or attachment message and its `message.created` outbox event commit together in Neon. The outbox publisher sends a persistent Celery task to the durable RabbitMQ queue and marks the event published only after the broker confirms publication. The Celery worker uses late acknowledgement, retries transient failures with exponential backoff and jitter, and routes permanently failed tasks to the durable dead-letter queue. Duplicate task execution is guarded by the outbox event's processed state; clients also upsert messages by the existing message ID.

Celery's worker-control (pidbox), reply, and worker-event (Gossip) queues are temporary, exclusive queues. This preserves remote-control, worker discovery, and event features while avoiding RabbitMQ 4.x's deprecated transient non-exclusive queue declaration. Task queues remain durable and persistent; retries, acknowledgements, and the outbox flow are unchanged.

The worker calls a token-protected internal endpoint on the API container, which forwards the existing `message.created` WebSocket event to every connected session for current conversation members. The queue is only a delivery/notification mechanism: messages and outbox state remain in PostgreSQL. If a recipient is offline, the message remains available through the existing conversation-history API and is loaded when that conversation is reopened. RabbitMQ acceptance or WebSocket socket-write success does not mark a message `DELIVERED`; the existing client delivery/read acknowledgements persist receipt timestamps in PostgreSQL.

For a safe two-account check, sign in as two users who share a conversation. Keep both conversations open and send a message to verify live delivery. Then close the recipient's session, send another message, reopen the recipient session, and verify that history contains it in chronological order and its receipt updates only after the client acknowledgement. Restart the worker to check that RabbitMQ retains queued tasks:

```powershell
docker compose restart celery-worker
docker compose ps
docker compose logs --tail 100 celery-worker outbox-publisher
```

The existing WebSocket manager is process-local. This Compose configuration intentionally runs one API service; multi-instance deployments need shared WebSocket coordination before scaling.

## Deploy sequence

### 1. Prepare PostgreSQL and preserve existing data

1. Create a managed PostgreSQL database in the same Render region as the API. Set its database name to `global_messenger_db`.
2. Keep the database private. Use the provider's internal/private connection URL for the API; do not allow public inbound database access unless you have a separate, restricted administrative need.
3. Before changing the app's `DATABASE_URL`, take a backup of the current database. If migrating local data, restore a custom-format `pg_dump` into a **new, empty** hosted database. Do not use `pg_restore --clean` or drop existing tables. The command-line tools prompt for passwords when `-W` is supplied; never put passwords in source control or chat.

Example commands (replace host and username with the values from the provider; these commands do not contain passwords):

```powershell
pg_dump -h <SOURCE_HOST> -U <SOURCE_USER> -W -d global_messenger_db -Fc -f global_messenger.dump
pg_restore -h <TARGET_HOST> -U <TARGET_USER> -W -d global_messenger_db --no-owner --no-acl --exit-on-error global_messenger.dump
```

Only restore to an empty target. Keep the dump securely outside the repository and remove it after verifying the migration and retaining a separate backup. The database contains file metadata, not attachment bytes: copy the existing `received_files` contents to the new persistent disk at `/var/data/received_files` as a separate step, preserving every storage key. Do not delete the local originals.

The application requires a psycopg SQLAlchemy URL and the exact database name:

```text
postgresql+psycopg://USER:PASSWORD@HOST:5432/global_messenger_db?sslmode=require
```

Use the provider URL's actual host/user/password only in Render's environment-variable UI. The app converts a provider's `postgresql://` prefix automatically.

### 2. Create the API service

1. Push this project to a private GitHub repository, ensuring `.env` files and database dumps are not committed.
2. In Render, create a Blueprint from the repository root and review `render.yaml` before applying it. The API service uses one paid instance and a 1 GB persistent disk; the database is provisioned separately. Render's GitHub integration enables auto-deploy from `main` by default (`render.yaml` leaves `autoDeploy` enabled), so `.github/workflows/ci.yml` handles CI checks without duplicating Render deployment. If you ever disable Render auto-deploy in the Render dashboard and prefer CI-gated deployments, store the Render Deploy Hook URL in a GitHub repository secret named `RENDER_DEPLOY_HOOK_URL` (never commit it) and trigger it only after CI jobs pass on `main`.
3. Set `DATABASE_URL` to the hosted PostgreSQL URL and `FRONTEND_ORIGINS` to the exact HTTPS frontend origin, without a trailing slash. Add custom frontend domains there too, comma-separated.
4. Apply `backend/migrations/0001_password_reset_tokens.sql` to the hosted database using a PostgreSQL client. The app does not apply schema migrations automatically in production.
5. Keep `JWT_SECRET_KEY` generated by Render. Do not replace it with a short sample value. Changing it later invalidates existing access tokens, so users will need to sign in again.
6. Deploy and wait for `GET /db-health` to return `{"status":"connected","database":"global_messenger_db"}`. `/health` is a process-only check; `/db-health` additionally checks PostgreSQL.

Render terminates TLS at the public edge. Users connect over HTTPS and WSS; do not expose an unencrypted public `ws://` or database URL.

### 3. Publish the frontend

1. Create a Cloudflare Pages project from the same Git repository.
2. Set the project root/output to `frontend` (or use the repository root with `frontend` as the output directory). No build command or Node package installation is needed for this static app.
3. After the API service has its public hostname, set these values in `frontend/runtime-config.js`, then deploy the frontend:

```js
window.GLOBAL_MESSENGER_CONFIG = {
  apiBaseUrl: "https://YOUR-API-HOST",
  websocketBaseUrl: "wss://YOUR-API-HOST",
};
```

These are public addresses, not secrets. If `websocketBaseUrl` is empty, the app derives `wss://` from an `https://` API URL. Never place `DATABASE_URL`, `JWT_SECRET_KEY`, SMS credentials, or other secrets in frontend files.

4. Set Render's `FRONTEND_ORIGINS` to the exact Cloudflare Pages URL, for example `https://YOUR-PROJECT.pages.dev`. The same allowlist is used for HTTP CORS and browser WebSocket Origin checks.
5. Use the provider-issued HTTPS domain first. Add a custom domain later and add its exact origin to `FRONTEND_ORIGINS`.

### 4. Production environment variables

The existing Render blueprint is not automatically provisioned with RabbitMQ, a Celery worker, or an outbox publisher. Keep `MESSAGE_DELIVERY_ENABLED=false` there to preserve the existing in-process WebSocket delivery. To enable queue delivery on another host, provision all three queue components, apply the outbox migration, then set the same broker URL and internal token in the appropriate API/worker services.

| Variable | Production value |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | Hosted PostgreSQL URL for `global_messenger_db`; stored only in Render |
| `DATABASE_AUTO_CREATE` | `false` |
| `JWT_SECRET_KEY` | Generated secret of at least 32 UTF-8 bytes |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Access token TTL in minutes (`15` recommended) |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh token session TTL in days (`7` recommended) |
| `REFRESH_COOKIE_SECURE` | `true` in production HTTPS deployments |
| `REFRESH_COOKIE_SAMESITE` | `none` when frontend (Cloudflare Pages) and API (Render) are on different domains |
| `FRONTEND_ORIGINS` | Comma-separated HTTPS frontend origins |
| `ATTACHMENTS_DIRECTORY` | `/var/data/received_files` |
| `FRONTEND_BASE_URL` | Public HTTPS URL of the frontend; used to build reset links |
| `SMTP_HOST` | SMTP server hostname |
| `SMTP_PORT` | SMTP port (587 for STARTTLS, or 465 when `SMTP_USE_SSL=true`) |
| `SMTP_USERNAME` | SMTP login name (optional if the server does not require auth) |
| `SMTP_PASSWORD` | SMTP login password (optional if the server does not require auth) |
| `SMTP_FROM_EMAIL` | Sender address accepted by the SMTP provider |
| `SMTP_USE_SSL` | `true` for implicit TLS (usually port 465); otherwise STARTTLS |
| `MESSAGE_DELIVERY_ENABLED` | `true` only after the outbox migration, RabbitMQ, worker, and publisher are ready |
| `CELERY_BROKER_URL` | Private AMQP URL supplied to the worker and outbox publisher |
| `INTERNAL_DELIVERY_TOKEN` | Shared random secret for worker-to-API WebSocket fan-out |
| `DELIVERY_API_URL` | Internal API URL reachable from the worker |
| `REDIS_URL` | Managed Redis URL (for example Render Key Value / Redis) for shared API rate limiting |
| `RATE_LIMIT_ENABLED` | `true` to enable Redis-backed rate limiting |
| `RATE_LIMIT_FAIL_OPEN` | `true` so a Redis outage does not block API traffic (`false` returns HTTP 503) |
| `RATE_LIMIT_*_MAX_REQUESTS` / `*_WINDOW_SECONDS` | Per-endpoint request limits for login, registration, password reset, user search, and message sending |

Password reset stays unavailable until `FRONTEND_BASE_URL`, `SMTP_HOST`, and
`SMTP_FROM_EMAIL` are configured. Configure SMTP credentials as a pair when
authentication is required. Reset links expire after 30 minutes and contain
single-use tokens; only token hashes are stored in PostgreSQL.

`backend/.env.example` is only a local template. Keep the real `backend/.env` private; `.gitignore` excludes `.env` and `.env.*` while allowing the example file.

## Existing auth and feature status

- Registration requires a 3-20 character username made only of letters, numbers, and underscores, a valid email address, and an 8+ character password containing a letter and a number. Passwords are bcrypt-hashed, and email/username uniqueness is enforced by PostgreSQL. Login accepts either username or email.
- `POST /auth/forgot-password` sends a time-limited reset link through SMTP; `POST /auth/reset-password` consumes its one-time token.
- `DELETE /auth/account` requires the current password and authenticated bearer token. Direct conversations and messages authored by the deleted account are removed; associated uploads, reactions, receipts, and memberships are cleaned up. Group ownership transfers to a remaining member; a group with no remaining members is deleted.
- Email verification is **not implemented**. Existing email registration/login remains enabled; do not represent accounts as verified. Add verification only after selecting an email provider and planning a backward-compatible schema/API change.
- Mobile-number registration and SMS OTP are **not implemented**. No phone fields or SMS provider credentials exist, so OTP must not be enabled or advertised until a real SMS provider is configured and tested.
- Existing REST and WebSocket routes remain in place. The WebSocket endpoint is `/conversations/{conversation_id}/ws`; the frontend uses WSS for public HTTPS deployments.

## Before inviting users

- Confirm the Render service is healthy and `/db-health` reports connected.
- Register two test accounts from the public frontend; sign in on separate browser sessions/devices and verify direct and group messaging, history, attachments, presence, typing, and receipts.
- Confirm the browser WebSocket URL begins with `wss://` and its first auth frame uses the existing JWT protocol.
- Confirm attachments remain downloadable after a service redeploy. Keep the local attachment backup until this succeeds.
- Verify that the production database has the existing users, conversations, messages, receipts, and attachments metadata. Do not test by deleting or resetting production data.
- Configure database backups and a restore procedure before real users depend on the service.

## Scaling boundary

WebSocket events (`message.created`, `message.updated`, `message.deleted`, `message.reactions.updated`, typing indicators, presence, and delivery/read receipts) are coordinated across backend instances via Redis Pub/Sub (`REDIS_URL` and `REDIS_PUBSUB_ENABLED=true`). However, local attachment files (`ATTACHMENTS_DIRECTORY`) are still stored on the instance filesystem rather than shared object storage. Keep a single attachment disk / single API instance on Render unless attachments are moved to shared object storage (for example S3-compatible storage).

## Official platform references

- [Render WebSockets](https://render.com/docs/websocket)
- [Render free-service limitations](https://render.com/docs/free)
- [Render persistent disks](https://render.com/docs/disks)
- [Render Postgres connection and private networking](https://render.com/docs/postgresql-creating-connecting)
- [Render current pricing](https://render.com/pricing)
- [Cloudflare Pages limits](https://developers.cloudflare.com/pages/platform/limits/)
- [Neon current pricing and Free-plan limits](https://neon.com/pricing)
