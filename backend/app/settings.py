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


def is_message_delivery_enabled() -> bool:
    value = os.getenv("MESSAGE_DELIVERY_ENABLED", "false").strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no"}:
        return False
    raise RuntimeError("MESSAGE_DELIVERY_ENABLED must be set to true or false")
