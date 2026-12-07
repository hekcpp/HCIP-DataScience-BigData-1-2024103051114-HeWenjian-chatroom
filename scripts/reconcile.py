# -*- coding: utf-8 -*-
"""两库对账：Redis 热区 vs MySQL 冷区。

检查五件事：
  1. 昵称占用集合 与 account 表是否一致
  2. 热窗口（200 条）与 message 表最近 200 条是否逐条一致
  3. 每个昵称的 seq 是否连续（找空洞）
  4. 幂等键是否有重复（重复归档应已被唯一索引丢弃）
  5. 归档队列积压量

用法：python scripts/reconcile.py
退出码：0 = 差异为 0，2 = 有差异
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from chatroom import core          # noqa: E402
from chatroom.storage import redis_client  # noqa: E402
from config import Config          # noqa: E402


def main():
    if not redis_client.ping():
        print("Redis 未连接")
        return 1
    rt, ps = core.rt(), core.ps()
    if not ps.pool.health(force=True):
        print("MySQL 未连接")
        return 1

    report = {}

    # ---------- 1. 昵称集合 ----------
    redis_nicks = set(rt.r.smembers("chat:nicknames") or [])
    mysql_nicks = set(ps.all_nicknames())
    only_redis = sorted(redis_nicks - mysql_nicks)
    only_mysql = sorted(mysql_nicks - redis_nicks)
    report["1_昵称集合"] = {
        "redis": len(redis_nicks), "mysql": len(mysql_nicks),
        "仅在Redis": only_redis[:10], "仅在MySQL": only_mysql[:10],
        "差异数": len(only_redis) + len(only_mysql),
    }

    # ---------- 2. 热窗口 ----------
    hot = rt.read_hot(Config.HOT_WINDOW_SIZE)[0]          # 新 -> 旧
    db_recent = ps.fetch_recent(Config.HOT_WINDOW_SIZE)    # 旧 -> 新
    db_ids = [m["msg_id"] for m in reversed(db_recent)]     # 转成 新 -> 旧
    hot_ids = [m["msg_id"] for m in hot]
    diff = [x for x in hot_ids if x not in set(db_ids)]
    report["2_热窗口"] = {
        "redis条数": len(hot_ids), "mysql最近": len(db_ids),
        "Redis有MySQL无": len(diff),
        "长度一致": len(hot_ids) == len(db_ids),
        "顺序一致": hot_ids == db_ids,
    }

    # ---------- 3. seq 连续性 ----------
    holes = []
    with ps.pool.cursor() as cur:
        cur.execute(
            "SELECT nickname, COUNT(*) AS cnt, MAX(seq) AS mx, MIN(seq) AS mn "
            "FROM message GROUP BY nickname HAVING mx <> cnt OR mn <> 1")
        for r in cur.fetchall():
            holes.append({"nickname": r["nickname"], "条数": r["cnt"],
                          "min": r["mn"], "max": r["mx"]})
    report["3_seq连续性"] = {"异常昵称数": len(holes), "样例": holes[:5]}

    # ---------- 4. 幂等重复 ----------
    dup = ps.duplicate_msg_ids()
    report["4_幂等重复"] = {"重复msg_id数": dup}

    # ---------- 5. 归档积压 ----------
    report["5_归档积压"] = rt.archive_backlog()

    # ---------- 输出 ----------
    total_diff = (report["1_昵称集合"]["差异数"]
                  + report["2_热窗口"]["Redis有MySQL无"]
                  + (0 if report["2_热窗口"]["长度一致"] else 1)
                  + report["3_seq连续性"]["异常昵称数"]
                  + report["4_幂等重复"]["重复msg_id数"])

    print("=" * 66)
    print("两库对账结果")
    print("=" * 66)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("-" * 66)
    print(f"总差异数：{total_diff}   ->  {'PASS' if total_diff == 0 else 'FAIL'}")
    print(f"MySQL：账号 {ps.account_count()} / 消息 {ps.message_count()} / 审计 {ps.audit_count()}")

    out = os.path.join(ROOT, "test_output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "reconcile.json"), "w", encoding="utf-8") as f:
        json.dump({"total_diff": total_diff, "report": report}, f, ensure_ascii=False, indent=2)
    return 0 if total_diff == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
