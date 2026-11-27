from redis import Redis

from app.config import Settings


def make_redis(settings: Settings) -> Redis:
    """Redis is a disposable cache (task state, rate limits, Celery broker). Never the only copy."""
    return Redis.from_url(settings.redis_url, decode_responses=True)
