# -*- coding: utf-8 -*-
"""N4 重建脚本：Redis 被清空后，从 MySQL 把热区重建回来，并对账。

重建哪些（可重建）：
  · chat:nicknames   <- account.nickname 全量
  · chat:seq         <- message 表每个昵称的 MAX(seq)
  · chat:hot         <- message 表最近 200 条（只回填 200，绝不灌全量）
不能重建（属易失状态，必须重新登录）：
  · 会话令牌 chat:sess:* / 昵称指针 chat:nick_token:*
  · 在线集合 chat:online、活跃映射 chat:active、刷屏标记 chat:dup:*

用法：
  python scripts/rebuild_redis.py            # 只重建 + 对账
  python scripts/rebuild_redis.py --flush    # 先真的清空 Redis 再重建（现场演示用）
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from chatroom import core            # noqa: E402
from chatroom.storage import keys    # noqa: E402
from chatroom.storage import redis_client  # noqa: E402
from config import Config            # noqa: E402


def main():
    do_flush = "--flush" in sys.argv

    if not redis_client.ping():
        print("Redis 未连接")
        return 1
    rt, ps = core.rt(), core.ps()
    if not ps.pool.health(force=True):
        print("MySQL 未连接，无法重建")
        return 1

    before = rt.stats()
    print("=" * 66)
    print("重建前 Redis 状态：", json.dumps(before, ensure_ascii=False))
    if do_flush:
        rt.r.flushdb()
        print("已执行 FLUSHDB —— 模拟 Redis 被清空（会话全部失效，需重新登录）")
        print("清空后：", json.dumps(rt.stats(), ensure_ascii=False))
    print("=" * 66)

    # 1) 昵称占用集合
    nicks = ps.all_nicknames()
    if nicks:
        rt.r.sadd(keys.KEY_NICKNAMES, *nicks)
    print(f"[1/3] 昵称集合重建：{len(nicks)} 个")

    # 2) 每昵称 seq 计数器
    seq_map = ps.seq_max_by_nick()
    if seq_map:
        rt.r.hset(keys.KEY_SEQ, mapping={k: v for k, v in seq_map.items()})
    print(f"[2/3] seq 计数器重建：{len(seq_map)} 个昵称")

    # 3) 热窗口（只回填最近 200 条）
    recent = ps.fetch_recent(Config.HOT_WINDOW_SIZE)
    rt.rebuild_hot(recent)
    print(f"[3/3] 热窗口重建：{len(recent)} 条（上限 {Config.HOT_WINDOW_SIZE}）")

    # ---------------- 对账 ----------------
    redis_nicks = set(rt.r.smembers(keys.KEY_NICKNAMES) or [])
    mysql_nicks = set(nicks)
    hot_ids = [m["msg_id"] for m in rt.read_hot(Config.HOT_WINDOW_SIZE)[0]]
    db_ids = [m["msg_id"] for m in reversed(ps.fetch_recent(Config.HOT_WINDOW_SIZE))]

    d1 = len(redis_nicks ^ mysql_nicks)
    d2 = len(set(hot_ids) ^ set(db_ids))
    order_ok = hot_ids == db_ids
    total_diff = d1 + d2 + (0 if order_ok else 1)

    print("-" * 66)
    print(f"昵称集合：Redis {len(redis_nicks)} / MySQL {len(mysql_nicks)}  差异 {d1}")
    print(f"热窗口  ：Redis {len(hot_ids)} / MySQL {len(db_ids)}  差异 {d2}  "
          f"顺序{'一致' if order_ok else '不一致'}")
    print(f"总差异：{total_diff}   ->  {'PASS（差异为 0）' if total_diff == 0 else 'FAIL'}")
    print("-" * 66)
    print("重建后 Redis 状态：", json.dumps(rt.stats(), ensure_ascii=False))
    print("注意：会话令牌不会重建，刚才的窗口需要重新登录（这是设计使然，令牌不可恢复）。")

    out = os.path.join(ROOT, "test_output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "rebuild.json"), "w", encoding="utf-8") as f:
        json.dump({"flushed": do_flush, "before": before, "after": rt.stats(),
                   "nickname_diff": d1, "hot_diff": d2, "order_ok": order_ok,
                   "total_diff": total_diff}, f, ensure_ascii=False, indent=2)
    return 0 if total_diff == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
