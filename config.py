# -*- coding: utf-8 -*-
"""全局配置。

所有参数都可以用环境变量覆盖，方便换机器、换密码而不改代码。
如果项目根目录存在 .env 文件，会先把它读进环境变量（只做 KEY=VALUE 的简单解析，
不依赖 python-dotenv），这样 .env.example 就不是摆设。已存在的环境变量优先级更高。
默认值对齐实训指导书的要求（热窗口 200 条、会话 30 分钟、去重 120 秒、离线 10 分钟）。
"""
import os


def _load_dotenv():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


_load_dotenv()


def _env(key, default, cast=str):
    raw = os.getenv(key)
    if raw is None or raw == "":
        return default
    return cast(raw)


class Config:
    # ---- Flask ----
    SECRET_KEY = _env("CHAT_SECRET_KEY", "chatroom-dev-key-change-before-demo")
    JSON_AS_ASCII = False
    PORT = _env("CHAT_PORT", 5000, int)

    # ---- Redis 5.0（实时状态层 / 热区）----
    REDIS_HOST = _env("CHAT_REDIS_HOST", "127.0.0.1")
    REDIS_PORT = _env("CHAT_REDIS_PORT", 6379, int)
    REDIS_DB = _env("CHAT_REDIS_DB", 0, int)
    REDIS_PASSWORD = os.getenv("CHAT_REDIS_PASSWORD") or None
    REDIS_MAX_CONNECTIONS = _env("CHAT_REDIS_MAX_CONN", 32, int)

    # ---- MySQL 8.0（持久事实 / 冷区）----
    MYSQL_HOST = _env("CHAT_MYSQL_HOST", "127.0.0.1")
    MYSQL_PORT = _env("CHAT_MYSQL_PORT", 3306, int)
    MYSQL_USER = _env("CHAT_MYSQL_USER", "chat_app")
    MYSQL_PASSWORD = _env("CHAT_MYSQL_PASSWORD", "chat_app_pwd")
    MYSQL_DB = _env("CHAT_MYSQL_DB", "chatroom")
    MYSQL_POOL_SIZE = _env("CHAT_MYSQL_POOL", 8, int)
    MYSQL_CONNECT_TIMEOUT = _env("CHAT_MYSQL_TIMEOUT", 3, int)

    # ---- 业务常量（对应指导书 6.1 / 5.2）----
    HOT_WINDOW_SIZE = 200        # Redis 热窗口最多保留的消息条数（F7）
    SESSION_TTL = 1800           # 会话令牌 30 分钟（F2）
    DUP_WINDOW = 120             # 同一昵称重复内容拦截窗口 120 秒（F4）
    OFFLINE_TIMEOUT = 600        # 10 分钟无活动视为离线（F5）
    MAX_CONTENT_LEN = 500        # 单条消息上限（F4）
    MAX_NICK_LEN = 32            # 昵称长度上限（F1）
    MIN_NICK_LEN = 1
    PAGE_SIZE = 20               # 历史每页条数（F6）

    # ---- 归档（写后异步落库）----
    ARCHIVE_INTERVAL = _env("CHAT_ARCHIVE_INTERVAL", 0.5, float)   # 归档轮询间隔（秒）
    ARCHIVE_BATCH = _env("CHAT_ARCHIVE_BATCH", 50, int)            # 单批最多条数
    ARCHIVE_MAX_RETRY = 5                                          # 单批重试上限

    # ---- 在线状态清理 ----
    SWEEP_INTERVAL = 60          # 每分钟清理一次超时在线成员

    # ---- 降级 ----
    DEGRADE_CACHE_TTL = 3        # MySQL 健康检查结果缓存 3 秒，避免故障时打爆连接
