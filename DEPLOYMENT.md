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
- `backend/app/database.py` accepts the standard `postgresql://` URL that providers commonly expose and selects the installed psycopg driver. In production it rejects loopback database hosts and adds `sslmode=require` if the provider URL does not already specify SSL.
- `DATABASE_AUTO_CREATE` preserves local development behavior but defaults to `false` in production. No Alembic setup or schema change exists in this project, so deploy against the existing schema or restore a reviewed database backup first. Do not use table-dropping migrations.
- `ATTACHMENTS_DIRECTORY` lets the existing attachment service write to the Render disk instead of the ephemeral app directory.
- `frontend/runtime-config.js` is the public, non-secret frontend configuration. The production API and WSS URLs are intentionally not committed.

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
2. In Render, create a Blueprint from the repository root and review `render.yaml` before applying it. The API service uses one paid instance and a 1 GB persistent disk; the database is provisioned separately.
3. Set `DATABASE_URL` to the hosted PostgreSQL URL and `FRONTEND_ORIGINS` to the exact HTTPS frontend origin, without a trailing slash. Add custom frontend domains there too, comma-separated.
4. Keep `JWT_SECRET_KEY` generated by Render. Do not replace it with a short sample value. Changing it later invalidates existing access tokens, so users will need to sign in again.
5. Deploy and wait for `GET /db-health` to return `{"status":"connected","database":"global_messenger_db"}`. `/health` is a process-only check; `/db-health` additionally checks PostgreSQL.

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

| Variable | Production value |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | Hosted PostgreSQL URL for `global_messenger_db`; stored only in Render |
| `DATABASE_AUTO_CREATE` | `false` |
| `JWT_SECRET_KEY` | Generated secret of at least 32 UTF-8 bytes |
| `FRONTEND_ORIGINS` | Comma-separated HTTPS frontend origins |
| `ATTACHMENTS_DIRECTORY` | `/var/data/received_files` |

`backend/.env.example` is only a local template. Keep the real `backend/.env` private; `.gitignore` excludes `.env` and `.env.*` while allowing the example file.

## Existing auth and feature status

- Registration uses the existing username, email, and password fields; passwords are bcrypt-hashed, and email/username uniqueness is enforced by PostgreSQL. Login accepts either username or email.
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

Do not increase `numInstances` or start multiple Uvicorn workers yet. `connection_manager` stores active sockets, presence, and typing state in memory, and local attachment files are not shared across instances. For horizontal scale, add Redis/pub-sub for cross-instance WebSocket coordination and object storage for attachments, then test reconnects and receipt delivery across instances.

## Official platform references

- [Render WebSockets](https://render.com/docs/websocket)
- [Render free-service limitations](https://render.com/docs/free)
- [Render persistent disks](https://render.com/docs/disks)
- [Render Postgres connection and private networking](https://render.com/docs/postgresql-creating-connecting)
- [Render current pricing](https://render.com/pricing)
- [Cloudflare Pages limits](https://developers.cloudflare.com/pages/platform/limits/)
- [Neon current pricing and Free-plan limits](https://neon.com/pricing)
