# -*- coding: utf-8 -*-
"""持久服务层：所有 MySQL 读写都在这里。

职责边界（指导书 4.2）：账号落库、消息归档、登录审计、历史分页查询。
禁止事项：不参与毫秒级判定（限流、在线、去重一律不查库）。
"""
import time
from datetime import datetime

from config import Config
from ..storage.mysql import get_pool


def _ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0)


def _dt_to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _row_to_msg(row) -> dict:
    return {
        "id": row["id"],
        "msg_id": row["msg_id"],
        "nickname": row["nickname"],
        "seq": row["seq"],
        "content": row["content"],
        "sent_ms": _dt_to_ms(row["sent_at"]),
    }


class PersistService:
    def __init__(self):
        self.pool = get_pool()
        self._last_lag_ms = []

    # ---------------- 健康状态（降级分支用） ----------------
    def healthy(self) -> bool:
        return self.pool.health()

    def mark_down(self):
        self.pool.mark_down()

    # ---------------- 账号 ----------------
    def ensure_account(self, nickname: str) -> bool:
        """昵称不存在则建档，存在则更新最近登录时间。返回是否新建。"""
        with self.pool.cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO account (nickname, status, created_at, last_login_at) "
                "VALUES (%s, 1, NOW(), NOW()) "
                "ON DUPLICATE KEY UPDATE last_login_at = NOW()",
                (nickname,),
            )
            return cur.rowcount == 1

    def nickname_exists(self, nickname: str) -> bool:
        with self.pool.cursor() as cur:
            cur.execute("SELECT 1 FROM account WHERE nickname = %s LIMIT 1", (nickname,))
            return cur.fetchone() is not None

    def all_nicknames(self):
        with self.pool.cursor() as cur:
            cur.execute("SELECT nickname FROM account ORDER BY id")
            return [r["nickname"] for r in cur.fetchall()]

    def account_count(self) -> int:
        with self.pool.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM account")
            return int(cur.fetchone()["c"])

    # ---------------- 消息归档 ----------------
    def bulk_archive(self, messages) -> int:
        """批量幂等落库。返回真正插入的条数（重复的幂等键会被唯一索引丢弃）。"""
        if not messages:
            return 0
        rows = [
            (m["msg_id"], m["nickname"], int(m["seq"]), m["content"], _ms_to_dt(int(m["sent_ms"])))
            for m in messages
        ]
        t0 = time.time()
        with self.pool.cursor(commit=True) as cur:
            cur.executemany(
                "INSERT IGNORE INTO message (msg_id, nickname, seq, content, sent_at) "
                "VALUES (%s, %s, %s, %s, %s)",
                rows,
            )
            inserted = cur.rowcount
        # 记录「发送 -> 落库」时延，供 N3 统计。
        # 只统计真实发送：造数脚本的补录消息（sent_ms 在过去、带 seeded 标记）不是实时链路的样本，
        # 混进来会把 P95 拉成几十秒甚至几小时，统计就失真了。
        now_ms = int(time.time() * 1000)
        for m in messages:
            if m.get("seeded"):
                continue
            lag = now_ms - int(m["sent_ms"])
            if 0 <= lag <= 60_000:
                self._last_lag_ms.append(lag)
        if len(self._last_lag_ms) > 2000:
            del self._last_lag_ms[:1000]
        _ = time.time() - t0
        return inserted

    @property
    def lag_stats(self) -> dict:
        data = sorted(self._last_lag_ms)
        if not data:
            return {"count": 0, "p50": 0, "p95": 0, "max": 0}
        def pct(p):
            idx = min(len(data) - 1, int(len(data) * p))
            return data[idx]
        return {"count": len(data), "p50": pct(0.5), "p95": pct(0.95), "max": data[-1]}

    # ---------------- 历史查询 ----------------
    def fetch_recent(self, limit=200):
        """最近 limit 条，返回「时间正序」（最老的在前），用于重建热窗口。"""
        with self.pool.cursor() as cur:
            cur.execute(
                "SELECT id, msg_id, nickname, seq, content, sent_at FROM message "
                "ORDER BY id DESC LIMIT %s", (limit,))
            rows = cur.fetchall()
        return [_row_to_msg(r) for r in reversed(rows)]

    def fetch_history(self, before_id=None, limit=None):
        """游标分页：比 OFFSET 稳定，翻页不会因为新消息插入而重复或漏。

        返回 (本页消息[新->旧], 是否还有更早的, 本页最小 id)
        """
        limit = limit or Config.PAGE_SIZE
        sql = ("SELECT id, msg_id, nickname, seq, content, sent_at FROM message ")
        args = []
        if before_id:
            sql += "WHERE id < %s "
            args.append(before_id)
        sql += "ORDER BY id DESC LIMIT %s"
        args.append(limit + 1)          # 多取一条判断还有没有下一页
        with self.pool.cursor() as cur:
            cur.execute(sql, tuple(args))
            rows = cur.fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        msgs = [_row_to_msg(r) for r in rows]
        next_cursor = rows[-1]["id"] if rows else None
        return msgs, has_more, next_cursor

    def seq_max_by_nick(self) -> dict:
        with self.pool.cursor() as cur:
            cur.execute("SELECT nickname, MAX(seq) AS mx FROM message GROUP BY nickname")
            return {r["nickname"]: int(r["mx"]) for r in cur.fetchall()}

    def message_count(self) -> int:
        with self.pool.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM message")
            return int(cur.fetchone()["c"])

    def duplicate_msg_ids(self) -> int:
        with self.pool.cursor() as cur:
            cur.execute("SELECT COUNT(*) - COUNT(DISTINCT msg_id) AS c FROM message")
            return int(cur.fetchone()["c"])

    # ---------------- 审计 ----------------
    def write_audit(self, nickname: str, action: str, ip: str) -> bool:
        try:
            with self.pool.cursor(commit=True) as cur:
                cur.execute(
                    "INSERT INTO audit_log (nickname, action, ip, created_at) VALUES (%s, %s, %s, NOW())",
                    (nickname, action, ip[:45]),
                )
            return True
        except Exception:
            # 审计失败不能阻塞用户（降级放行），只降级记日志
            self.mark_down()
            return False

    def audit_count(self) -> int:
        with self.pool.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM audit_log")
            return int(cur.fetchone()["c"])
