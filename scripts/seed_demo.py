# -*- coding: utf-8 -*-
"""演示数据：造 5 个昵称 + 300 条历史消息。

为什么要直连服务层而不是走 HTTP：
  造数要控制 sent_ms（把消息摊到过去两小时内），走接口只能拿到「现在」。
  这不会绕过业务正确性——限流/去重是给真人用的，造数脚本自己保证内容不重复。

用法：
  python scripts/seed_demo.py           # 追加 300 条
  mysql -uroot -p < sql/01_schema.sql   # 想重来的话，先重跑建表脚本清库
"""
import os
import random
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from chatroom import core        # noqa: E402
from chatroom.storage import keys  # noqa: E402

NICKS = ["张伟", "李娜", "王强", "刘洋", "陈静"]

SCRIPT = [
    "今晚谁去机房？帮我占个座",
    "我刚跑完 redis-benchmark，单机 8 万 QPS",
    "热窗口为什么是 200 条，不是 500？",
    "内存换来的读性能，200 条够翻一屏了",
    "MySQL 那边的归档队列积压了吗",
    "刚看了下是 0，后台每 0.5 秒扫一次",
    "清空 Redis 试试重建脚本？",
    "重建完了，和 MySQL 差异 0，挺稳",
    "旁路缓存最怕的就是回填全量",
    "所以只允许回填最近 200 条",
    "限流那条用 SET NX EX 一条命令搞定",
    "先读后写就会有竞态，两个线程都以为自己是第一个",
    "顶号登录会踢掉旧窗口，这个逻辑挺贴心",
    "审计表真的每条登录都写吗",
    "写了，nickname+created_at 复合索引",
    "历史翻页用游标不用 OFFSET，翻到后面不会越翻越慢",
    "你们测过 P95 吗",
    "25 毫秒左右，发 1000 条之后还是这个数",
    "那说明历史量增长没影响发送路径",
    "因为发送路径根本不碰 MySQL",
    "老师会抽查函数讲解，别只背结论",
    "我把 services 拆成 realtime 和 persist 两个文件了",
    "视图层现在一个 redis 调用都没有",
    "check_layering.py 现场跑一下就知道了",
    "SQL 那三张表的约束都建全了吗",
    "昵称唯一、幂等键唯一、昵称加序号唯一，一共三个唯一约束",
    "seq 是干嘛的",
    "每个昵称内的第几条，重建的时候能查出有没有空洞",
    "今晚几点走",
    "等我跑完这轮压测，十分钟",
    "顺便把 README 补一下，六次提交凑够没",
    "已经七次了",
    "答辩要现场演示降级，记得先把 MySQL 停掉",
    "停掉之后页面顶部会出橙色横幅",
    "那 Redis 停掉呢",
    "Redis 停掉就全站 503，实时层没了没法玩",
    "这个区别要在报告里写清楚",
    "一个是降级放行，一个是不可用，性质不一样",
    "对账脚本输出为空才算过",
    "我这边已经空了，你那边呢",
    "空了，差异 0",
    "走不走，再不走食堂没饭了",
    "走走走，电脑别关，让归档线程再跑一会儿",
]


def main():
    rt, ps = core.rt(), core.ps()
    if not ps.pool.health(force=True):
        print("MySQL 连不上，先启动 MySQL80")
        return 1

    total = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    now_ms = int(time.time() * 1000)
    span = 2 * 3600 * 1000          # 摊到过去两小时

    # 账号
    for n in NICKS:
        ps.ensure_account(n)
        rt.r.sadd(keys.KEY_NICKNAMES, n)

    # 让 5 个人轮流说话。为了让 300 条内容不重复又不显得像机器生成，
    # 用「原句 / @某人原句 / 不同语气后缀」组合，读起来像正常聊天。
    variants = ["", "（刚又试了一遍）", "，确认一下", "，我这边也是",
                "（截图发群里了）", "，先记下来", "，有道理", "，我再看看"]
    msgs = []
    for i in range(total):
        nick = NICKS[i % len(NICKS)]
        base = SCRIPT[(i * 7) % len(SCRIPT)]
        lap = i // len(SCRIPT)
        suffix = variants[(i // 3) % len(variants)]
        if lap == 0:
            text = base + suffix
        elif lap % 2 == 1:
            text = f"@{NICKS[(i + 1) % len(NICKS)]} {base}{suffix}"
        else:
            text = f"{base}{suffix}"
        sent = now_ms - span + int(span * i / total) + random.randint(0, 800)
        seq = rt.next_seq(nick)
        msgs.append({
            "msg_id": str(uuid.uuid4()),
            "nickname": nick,
            "seq": seq,
            "content": text,
            "sent_ms": sent,
            # 补录标记：这条不是实时链路上发出来的，统计落地时延时要跳过
            "seeded": True,
        })

    # 直接压入归档队列，由后台线程批量落库（顺便验证归档路径）
    for m in msgs:
        rt.enqueue_archive(m)
    # 热窗口只留最后 200 条
    rt.rebuild_hot(msgs[-200:])

    print(f"已生成 {len(msgs)} 条消息，等待后台归档…")
    t0 = time.time()
    want = ps.message_count() + len(msgs)
    while time.time() - t0 < 30:
        if ps.message_count() >= want:
            break
        time.sleep(0.3)
    print(f"MySQL 消息总数：{ps.message_count()}，账号：{ps.account_count()}")
    print(f"Redis 热窗口：{rt.hot_length()} 条，昵称集合：{rt.r.scard(keys.KEY_NICKNAMES)} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
