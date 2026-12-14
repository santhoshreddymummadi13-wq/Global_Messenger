from dataclasses import dataclass
import os


DEFAULT_FRONTEND_ORIGINS = (
    "http://127.0.0.1:5500,http://localhost:5500"
)
DEFAULT_REDIS_KEY_PREFIX = "global_messenger:ratelimit"


@dataclass(frozen=True)
class RateLimitRule:
    scope: str
    max_requests: int
    window_seconds: int


_RATE_LIMIT_DEFAULTS: dict[str, tuple[str, int, str, int]] = {
    "login": (
        "RATE_LIMIT_LOGIN_MAX_REQUESTS",
        10,
        "RATE_LIMIT_LOGIN_WINDOW_SECONDS",
        60,
    ),
    "register": (
        "RATE_LIMIT_REGISTER_MAX_REQUESTS",
        5,
        "RATE_LIMIT_REGISTER_WINDOW_SECONDS",
        60,
    ),
    "password_reset": (
        "RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS",
        5,
        "RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS",
        60,
    ),
    "user_search": (
        "RATE_LIMIT_USER_SEARCH_MAX_REQUESTS",
        30,
        "RATE_LIMIT_USER_SEARCH_WINDOW_SECONDS",
        60,
    ),
    "message_send": (
        "RATE_LIMIT_MESSAGE_SEND_MAX_REQUESTS",
        60,
        "RATE_LIMIT_MESSAGE_SEND_WINDOW_SECONDS",
        60,
    ),
}


def read_boolean_setting(name: str, default: bool) -> bool:
    value = os.getenv(name, str(default)).strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no"}:
        return False
    raise RuntimeError(f"{name} must be set to true or false")


def read_positive_int_setting(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        parsed = int(raw_value.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return parsed


def read_positive_float_setting(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        parsed = float(raw_value.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive number") from exc
    if parsed <= 0:
        raise RuntimeError(f"{name} must be a positive number")
    return parsed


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
    return read_boolean_setting("MESSAGE_DELIVERY_ENABLED", default=False)


def get_redis_url() -> str | None:
    value = os.getenv("REDIS_URL", "").strip()
    return value or None


def get_redis_key_prefix() -> str:
    value = os.getenv("REDIS_KEY_PREFIX", DEFAULT_REDIS_KEY_PREFIX).strip()
    return value or DEFAULT_REDIS_KEY_PREFIX


def is_rate_limit_enabled() -> bool:
    return read_boolean_setting("RATE_LIMIT_ENABLED", default=True)


def is_rate_limit_fail_open() -> bool:
    return read_boolean_setting("RATE_LIMIT_FAIL_OPEN", default=True)


def get_rate_limit_redis_timeout() -> float:
    return read_positive_float_setting("RATE_LIMIT_REDIS_TIMEOUT_SECONDS", 1.0)


def get_rate_limit_rule(scope: str) -> RateLimitRule:
    config = _RATE_LIMIT_DEFAULTS.get(scope)
    if config is None:
        raise ValueError(f"Unknown rate limit scope: {scope}")
    max_env, default_max, window_env, default_window = config
    return RateLimitRule(
        scope=scope,
        max_requests=read_positive_int_setting(max_env, default_max),
        window_seconds=read_positive_int_setting(window_env, default_window),
    )
