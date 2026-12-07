# -*- coding: utf-8 -*-
"""Redis 连接（实时状态层）。"""
import redis

from config import Config

_pool = None


def get_redis() -> "redis.Redis":
    """进程内共享一个连接池。

    decode_responses=True：拿到的直接是 str，避免每处手写 .decode()。
    """
    global _pool
    if _pool is None:
        _pool = redis.ConnectionPool(
            host=Config.REDIS_HOST,
            port=Config.REDIS_PORT,
            db=Config.REDIS_DB,
            password=Config.REDIS_PASSWORD,
            max_connections=Config.REDIS_MAX_CONNECTIONS,
            socket_timeout=3,
            socket_connect_timeout=3,
            decode_responses=True,
            protocol=2,          # Redis 5.0 不支持 RESP3，显式用 RESP2 避免自动回退告警
        )
    return redis.Redis(connection_pool=_pool)


def ping() -> bool:
    try:
        return bool(get_redis().ping())
    except Exception:
        return False
