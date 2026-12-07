# -*- coding: utf-8 -*-
"""实时服务层：所有 Redis 读写都在这里。

设计要点（对应指导书 4.2 / 4.3）：
  · 只碰 Redis，不落库 —— 历史分页一概不在这里做。
  · 一切「判断 + 写入」都用单条命令完成：
      昵称占位 -> SADD          （A2）
      单点登录 -> SET ... NX EX （A2）
      重复内容 -> SET ... NX EX （A2）
  · 每个方法都只做一件事，视图层看不到任何 redis 调用（A1）。
"""
import hashlib
import json
import time
import uuid

from config import Config
from ..storage import keys
from ..storage import redis_client


def _now_ms() -> int:
    return int(time.time() * 1000)


def content_hash(content: str) -> str:
    return hashlib.sha1(content.encode("utf-8")).hexdigest()[:16]


class RealtimeService:
    def __init__(self, conn=None):
        self.r = conn or redis_client.get_redis()

    # ==================================================================
    # 1. 昵称与会话（登录 / 登出 / 在线）
    # ==================================================================
    def claim_session(self, nickname: str, ip: str, takeover: bool = False) -> dict:
        """签发会话令牌。

        返回 {'ok': bool, 'token': str|None, 'reason': str, 'occupied': bool}
        · 单点登录用 SET NX EX 一条命令完成「判定 + 占位」，不存在先读后写。
        · takeover=True 表示用户在前端确认了「顶号」，此时清掉旧令牌再占位。
        """
        token = uuid.uuid4().hex
        pointer = keys.nick_token_key(nickname)

        ok = self.r.set(pointer, token, nx=True, ex=Config.SESSION_TTL)
        if ok is None:
            if not takeover:
                old = self.r.get(pointer)
                return {"ok": False, "token": None, "occupied": True,
                        "reason": "该昵称正在别处使用，可选择顶号登录", "old_token": old}
            # 顶号：删掉旧令牌（旧页面下一次请求就会被踢回登录页）
            old = self.r.get(pointer)
            if old:
                self.r.delete(keys.session_key(old))
            self.r.set(pointer, token, ex=Config.SESSION_TTL)

        payload = json.dumps({
            "nickname": nickname,
            "ip": ip,
            "login_at": _now_ms(),
            "last_seen": _now_ms(),
        }, ensure_ascii=False)
        self.r.set(keys.session_key(token), payload, ex=Config.SESSION_TTL)

        # 昵称占用集合：SADD 是原子的，返回 1 表示「本次抢到」
        claimed = self.r.sadd(keys.KEY_NICKNAMES, nickname)

        # 在线集合 + 活跃时间（易失状态，丢了不影响正确性）
        pipe = self.r.pipeline()
        pipe.sadd(keys.KEY_ONLINE, nickname)
        pipe.hset(keys.KEY_ACTIVE, nickname, _now_ms())
        pipe.execute()

        return {"ok": True, "token": token, "reason": "ok",
                "occupied": False, "is_new_nickname": bool(claimed)}

    def load_session(self, token: str):
        """读会话；命中则滑动续期（30 分钟无操作自然过期）。"""
        if not token:
            return None
        key = keys.session_key(token)
        raw = self.r.get(key)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except Exception:
            return None

        pipe = self.r.pipeline()
        pipe.expire(key, Config.SESSION_TTL)                       # 滑动续期
        pipe.expire(keys.nick_token_key(data["nickname"]), Config.SESSION_TTL)
        pipe.hset(keys.KEY_ACTIVE, data["nickname"], _now_ms())     # 活跃时间
        pipe.execute()
        return data

    def drop_session(self, token: str):
        """登出：清理令牌、指针、在线集合、活跃映射。返回昵称，便于写审计。"""
        if not token:
            return None
        key = keys.session_key(token)
        raw = self.r.get(key)
        nickname = None
        if raw:
            try:
                nickname = json.loads(raw).get("nickname")
            except Exception:
                nickname = None
        pipe = self.r.pipeline()
        pipe.delete(key)
        if nickname:
            # 指针比对后再删：避免把「已经顶号登录」的新会话误删
            self.r.eval(
                "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) else return 0 end",
                1, keys.nick_token_key(nickname), token,
            )
            pipe.srem(keys.KEY_ONLINE, nickname)
            pipe.hdel(keys.KEY_ACTIVE, nickname)
        pipe.execute()
        return nickname

    def online_members(self):
        return sorted(self.r.smembers(keys.KEY_ONLINE) or [])

    def online_count(self) -> int:
        return int(self.r.scard(keys.KEY_ONLINE))

    def touch_active(self, nickname: str):
        """心跳：刷新活跃时间，同时把成员补回在线集合（防被误清理）。"""
        pipe = self.r.pipeline()
        pipe.hset(keys.KEY_ACTIVE, nickname, _now_ms())
        pipe.sadd(keys.KEY_ONLINE, nickname)
        pipe.execute()

    def sweep_offline(self, timeout=None) -> int:
        """定时清理：超过 10 分钟没动静的成员从在线集合移除。返回清理人数。"""
        timeout = timeout or Config.OFFLINE_TIMEOUT
        now = _now_ms()
        active = self.r.hgetall(keys.KEY_ACTIVE) or {}
        gone = [n for n, ts in active.items() if now - int(ts) > timeout * 1000]
        if gone:
            pipe = self.r.pipeline()
            pipe.srem(keys.KEY_ONLINE, *gone)
            pipe.hdel(keys.KEY_ACTIVE, *gone)
            pipe.execute()
        return len(gone)

    # ==================================================================
    # 2. 限流与计数器
    # ==================================================================
    def try_accept_content(self, nickname: str, content: str):
        """120 秒内同一昵称发同样内容 -> 拒绝。返回 (是否放行, 剩余秒数)。

        用 SET ... NX EX 一条命令完成「判定 + 打标记」，并发下不会出现
        两个线程同时判定通过的窗口。
        """
        key = keys.dup_key(nickname, content_hash(content))
        ok = self.r.set(key, "1", nx=True, ex=Config.DUP_WINDOW)
        if ok is None:
            ttl = self.r.ttl(key)
            return False, max(0, int(ttl)) if ttl and ttl > 0 else Config.DUP_WINDOW
        return True, 0

    def next_seq(self, nickname: str) -> int:
        """该昵称内的消息序号（配合 MySQL 的 nickname+seq 复合唯一索引）。"""
        return int(self.r.hincrby(keys.KEY_SEQ, nickname, 1))

    # ==================================================================
    # 3. 热消息窗口（最近 200 条）
    # ==================================================================
    def push_hot(self, msg: dict):
        """写热窗口并裁剪到 200 条。两条命令放进一个事务，长度不会溢出。"""
        pipe = self.r.pipeline(transaction=True)
        pipe.lpush(keys.KEY_HOT, json.dumps(msg, ensure_ascii=False))
        pipe.ltrim(keys.KEY_HOT, 0, Config.HOT_WINDOW_SIZE - 1)
        pipe.execute()

    def read_hot(self, limit=20, with_score=False):
        """从热窗口读最近 limit 条（新的在前）。返回 (消息列表, 窗口总长度)。"""
        raw = self.r.lrange(keys.KEY_HOT, 0, limit - 1) or []
        total = self.hot_length()
        out = []
        for item in raw:
            try:
                out.append(json.loads(item))
            except Exception:
                continue
        return out, total

    def hot_length(self) -> int:
        return int(self.r.llen(keys.KEY_HOT))

    def rebuild_hot(self, messages):
        """用 MySQL 里的最近 200 条重建热窗口（messages 按时间正序传入）。"""
        pipe = self.r.pipeline(transaction=True)
        pipe.delete(keys.KEY_HOT)
        for m in messages:
            pipe.lpush(keys.KEY_HOT, json.dumps(m, ensure_ascii=False))
        pipe.execute()

    # ==================================================================
    # 4. 归档队列（写后异步落库的可靠队列）
    # ==================================================================
    def enqueue_archive(self, msg: dict):
        self.r.lpush(keys.KEY_ARCHIVE_PENDING, json.dumps(msg, ensure_ascii=False))

    def pop_archive_batch(self, size):
        """RPOPLPUSH：从待写队列原子搬到「处理中」队列，进程被杀也不丢。"""
        batch = []
        for _ in range(size):
            item = self.r.rpoplpush(keys.KEY_ARCHIVE_PENDING, keys.KEY_ARCHIVE_PROCESSING)
            if item is None:
                break
            batch.append(item)
        return batch

    def ack_archive(self, items):
        if not items:
            return
        pipe = self.r.pipeline()
        for it in items:
            pipe.lrem(keys.KEY_ARCHIVE_PROCESSING, 1, it)
        pipe.execute()

    def nack_archive(self, items):
        """落库失败：先移出处理中队列，再按「旧->新」的顺序塞回待写队列右端。"""
        if not items:
            return
        pipe = self.r.pipeline()
        for it in items:
            pipe.lrem(keys.KEY_ARCHIVE_PROCESSING, 1, it)
        for it in reversed(items):      # RPOP 从右端取，最右端必须是这批里最旧的
            pipe.rpush(keys.KEY_ARCHIVE_PENDING, it)
        pipe.execute()

    def requeue_processing_on_boot(self) -> int:
        """启动时把上次残留的「处理中」任务回灌，保证归档不丢。"""
        moved = 0
        while True:
            item = self.r.rpoplpush(keys.KEY_ARCHIVE_PROCESSING, keys.KEY_ARCHIVE_PENDING)
            if item is None:
                break
            moved += 1
            if moved > 10000:
                break
        return moved

    def archive_backlog(self) -> dict:
        return {
            "pending": int(self.r.llen(keys.KEY_ARCHIVE_PENDING)),
            "processing": int(self.r.llen(keys.KEY_ARCHIVE_PROCESSING)),
            "accounts": int(self.r.scard(keys.KEY_ACCOUNT_PENDING)),
        }

    # ==================================================================
    # 4.5 降级期间的账号补写队列
    # ==================================================================
    def enqueue_account(self, nickname: str):
        """MySQL 不可用时，新建昵称先记在集合里，恢复后补写 account 表。"""
        self.r.sadd(keys.KEY_ACCOUNT_PENDING, nickname)

    def pop_account_batch(self, size=100):
        """SPOP 原子弹出（集合天然去重，同一个昵称不会重复补写）。"""
        try:
            got = self.r.spop(keys.KEY_ACCOUNT_PENDING, size)
        except Exception:
            return []
        if not got:
            return []
        return got if isinstance(got, list) else [got]

    def nack_account(self, nickname: str):
        self.r.sadd(keys.KEY_ACCOUNT_PENDING, nickname)

    # ==================================================================
    # 5. 统计 / 运维
    # ==================================================================
    def stats(self) -> dict:
        return {
            "hot_len": self.hot_length(),
            "online": self.online_count(),
            "nicknames": int(self.r.scard(keys.KEY_NICKNAMES)),
            "backlog": self.archive_backlog(),
        }
