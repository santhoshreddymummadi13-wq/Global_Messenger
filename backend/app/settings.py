import os


DEFAULT_FRONTEND_ORIGINS = (
    "http://127.0.0.1:5500,http://localhost:5500"
)


def get_frontend_origins() -> list[str]:
    return [
        origin.strip()
        for origin in os.getenv(
            "FRONTEND_ORIGINS",
            DEFAULT_FRONTEND_ORIGINS,
        ).split(",")
        if origin.strip()
    ]
