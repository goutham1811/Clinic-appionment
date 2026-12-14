"""Caps on anonymous chat (plan D41, D48, D49): per session, per IP per hour, and a daily budget.

Redis holds the counters (a disposable cache, no migration). If Redis is slow or down the counters
fall back to this process's memory, so a cache outage never opens or closes the chat by itself.
The urgent keyword stage never goes through here: it runs first and is neither counted nor capped.
Session ids and IPs are stored only as keyed hashes. Nothing here sees message text.
"""

import hmac
import logging
import secrets
from collections import defaultdict
from datetime import datetime
from typing import Literal

from redis import Redis

from app.auth.crypto import keyed_hash
from app.config import Settings

log = logging.getLogger("app.anonymous_caps")

Verdict = Literal["ok", "session", "ip", "daily"]
TOKEN_HEADER = "X-Anonymous-Session"
REDIS_TIMEOUT_S = 0.1


def new_session_token(secret: str) -> str:
    """A server-issued anonymous session id, signed so a client cannot make one up."""
    session_id = secrets.token_hex(8)
    return f"{session_id}.{_sign(secret, session_id)}"


def valid_session_id(secret: str, token: str | None) -> str | None:
    if not token or token.count(".") != 1:
        return None
    session_id, signature = token.split(".")
    if not hmac.compare_digest(signature, _sign(secret, session_id)):
        return None
    return session_id


def _sign(secret: str, session_id: str) -> str:
    return keyed_hash(secret, "anonymous-session", session_id)[:32]


class AnonymousCaps:
    def __init__(self, settings: Settings, redis: Redis | None):
        self._settings = settings
        self._redis = redis
        self._memory: dict[str, int] = defaultdict(int)

    def _incr(self, key: str, ttl_s: int) -> int:
        if self._redis is not None:
            try:
                pipe = self._redis.pipeline()
                pipe.incr(key)
                pipe.expire(key, ttl_s)
                return int(pipe.execute()[0])
            except Exception as exc:  # noqa: BLE001  (fall back to memory; never fail the chat)
                log.warning("anonymous_caps_redis_failed error=%s", type(exc).__name__)
        self._memory[key] += 1
        return self._memory[key]

    def check(self, *, session_id: str, ip: str, now: datetime) -> Verdict:
        """Count one non-urgent anonymous message and say which cap, if any, it is over."""
        s, secret = self._settings, self._settings.auth_secret
        ip_hash = keyed_hash(secret, "anonymous-ip", ip)[:16]
        hour = now.strftime("%Y%m%d%H")
        day = now.strftime("%Y%m%d")
        per_session = self._incr(f"anon:s:{session_id}", 86400)
        per_ip = self._incr(f"anon:ip:{ip_hash}:{hour}", 7200)
        daily = self._incr(f"anon:day:{day}", 172800)
        if per_session > s.anonymous_messages_per_session:
            return "session"
        if per_ip > s.anonymous_messages_per_ip_per_hour:
            return "ip"
        if daily > s.anonymous_daily_message_budget:
            return "daily"
        return "ok"
