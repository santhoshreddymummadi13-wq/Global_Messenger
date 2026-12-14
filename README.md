# Global Messenger

Global Messenger is a FastAPI/PostgreSQL messenger with a dependency-free browser
frontend. It retains its existing JWT bearer authentication and WebSocket protocol.

## Local setup

```powershell
Copy-Item backend\.env.example backend\.env
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload
```

Serve the frontend separately:

```powershell
Set-Location frontend
python -m http.server 5500 --bind 127.0.0.1
```

Open `http://127.0.0.1:5500`. The backend must be reachable at
`http://127.0.0.1:8000`.

Configure `DATABASE_URL`, `JWT_SECRET_KEY`, `FRONTEND_ORIGINS`, and the optional
SMTP variables in `backend/.env`. Keep real environment files out of Git.

## Database migration

Existing databases must receive the additive user-management migration:

```text
backend/migrations/0003_user_management.sql
```

The migration adds first name, last name, administrator status, token version,
deactivation timestamp, and an active-user index. It does not recreate or delete
existing tables or records.

## User-management APIs

- `POST /auth/register`
- `POST /auth/login`
- `POST /auth/logout`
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

The existing `/users/search`, conversation, message, attachment, and WebSocket
routes remain unchanged. Passwords are Argon2-hashed; existing bcrypt hashes are
accepted and upgraded to Argon2 after a successful login.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -p "test_*.py"
Set-Location frontend
npm test
```
