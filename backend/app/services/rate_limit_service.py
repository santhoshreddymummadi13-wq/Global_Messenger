from __future__ import annotations

import logging
from dataclasses import dataclass
from threading import Lock
from typing import Any

from fastapi import HTTPException, Request, status
from redis import Redis
from redis.exceptions import RedisError

from ..settings import (
    RateLimitRule,
    get_rate_limit_redis_timeout,
    get_rate_limit_rule,
    get_redis_key_prefix,
    get_redis_url,
    is_rate_limit_enabled,
    is_rate_limit_fail_open,
)

logger = logging.getLogger(__name__)

# Atomically increments the window counter and guarantees a positive TTL so
# crashed callers never leave unbounded keys without expiration.
_FIXED_WINDOW_LUA = """
local current = tonumber(redis.call("INCR", KEYS[1]))
if current == 1 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
end
local ttl = tonumber(redis.call("TTL", KEYS[1]))
if ttl < 0 then
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
    ttl = tonumber(ARGV[1])
end
return {current, ttl}
"""

_client_lock = Lock()
_cached_config: tuple[str, float] | None = None
_cached_client: Redis | None = None
_cached_script: Any = None


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int
    count: int


def get_client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _get_redis_client_and_script() -> tuple[Redis, Any] | tuple[None, None]:
    redis_url = get_redis_url()
    if not redis_url:
        return None, None

    timeout = get_rate_limit_redis_timeout()
    config = (redis_url, timeout)

    global _cached_config, _cached_client, _cached_script
    with _client_lock:
        if _cached_client is not None and _cached_config == config:
            return _cached_client, _cached_script

        previous_client = _cached_client
        client = Redis.from_url(
            redis_url,
            decode_responses=False,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
            health_check_interval=30,
        )
        script = client.register_script(_FIXED_WINDOW_LUA)
        _cached_config = config
        _cached_client = client
        _cached_script = script

    if previous_client is not None:
        try:
            previous_client.close()
        except (RedisError, OSError) as exc:
            logger.debug(
                "Ignoring previous Redis client close error (%s)", type(exc).__name__
            )
    return client, script


def close_redis_client() -> None:
    global _cached_config, _cached_client, _cached_script
    with _client_lock:
        client = _cached_client
        _cached_config = None
        _cached_client = None
        _cached_script = None
    if client is not None:
        try:
            client.close()
        except (RedisError, OSError) as exc:
            logger.debug("Ignoring Redis client close error (%s)", type(exc).__name__)


def check_redis_health() -> bool:
    """Return True when REDIS_URL is configured and Redis responds to PING."""
    try:
        client, _ = _get_redis_client_and_script()
    except (RedisError, OSError, ValueError) as exc:
        logger.warning(
            "Redis configuration or connection error (%s)", type(exc).__name__
        )
        return False
    if client is None:
        return False
    try:
        return bool(client.ping())
    except (RedisError, OSError) as exc:
        logger.warning("Redis health check failed (%s)", type(exc).__name__)
        return False


def _build_rate_limit_key(bucket: str, identifier: str) -> str:
    prefix = get_redis_key_prefix().rstrip(":")
    return f"{prefix}:{bucket}:{identifier}"


def evaluate_rate_limit(
    *,
    bucket: str,
    identifier: str,
    rule: RateLimitRule,
    redis_client: Redis | None = None,
) -> RateLimitDecision | None:
    """Evaluate and atomically increment a fixed-window rate-limit counter.

    Returns None if disabled or Redis is unavailable in fail-open mode.
    """
    if not is_rate_limit_enabled():
        return None

    script: Any
    try:
        if redis_client is not None:
            script = redis_client.register_script(_FIXED_WINDOW_LUA)
        else:
            redis_client, script = _get_redis_client_and_script()
    except (RedisError, OSError, ValueError) as exc:
        logger.warning("Redis rate limiter unavailable (%s)", type(exc).__name__)
        if is_rate_limit_fail_open():
            return None
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Rate limiting service is temporarily unavailable.",
        ) from exc

    if redis_client is None or script is None:
        return None

    redis_key = _build_rate_limit_key(bucket, identifier)
    try:
        raw_result = script(keys=[redis_key], args=[rule.window_seconds])
        current_count = int(raw_result[0])
        ttl = int(raw_result[1])
    except (RedisError, OSError, ValueError, TypeError, IndexError) as exc:
        logger.warning("Redis rate limiter failed (%s)", type(exc).__name__)
        if is_rate_limit_fail_open():
            return None
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Rate limiting service is temporarily unavailable.",
        ) from exc

    reset_seconds = ttl if ttl > 0 else rule.window_seconds
    remaining = max(0, rule.max_requests - current_count)
    return RateLimitDecision(
        allowed=current_count <= rule.max_requests,
        limit=rule.max_requests,
        remaining=remaining,
        reset_seconds=reset_seconds,
        count=current_count,
    )


def enforce_rate_limit(
    *,
    scope: str,
    identifier: str,
    bucket: str | None = None,
    redis_client: Redis | None = None,
) -> RateLimitDecision | None:
    """Enforce a configured rate-limit rule, raising HTTP 429 when exceeded."""
    rule = get_rate_limit_rule(scope)
    decision = evaluate_rate_limit(
        bucket=bucket or scope,
        identifier=identifier,
        rule=rule,
        redis_client=redis_client,
    )
    if decision is not None and not decision.allowed:
        retry_after = str(max(1, decision.reset_seconds))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
            headers={
                "Retry-After": retry_after,
                "X-RateLimit-Limit": str(decision.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": retry_after,
            },
        )
    return decision


def enforce_ip_rate_limit(
    request: Request,
    *,
    scope: str,
    bucket: str | None = None,
) -> None:
    enforce_rate_limit(
        scope=scope,
        bucket=bucket or scope,
        identifier=f"ip:{get_client_ip(request)}",
    )


def enforce_user_rate_limit(
    user_id: int,
    *,
    scope: str,
    bucket: str | None = None,
) -> None:
    enforce_rate_limit(
        scope=scope,
        bucket=bucket or scope,
        identifier=f"user:{user_id}",
    )
