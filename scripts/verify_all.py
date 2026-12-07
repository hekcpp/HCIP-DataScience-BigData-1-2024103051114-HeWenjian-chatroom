# -*- coding: utf-8 -*-
"""一键验收：把指导书 6.1 的 F1~F7 逐条跑一遍（走真实 HTTP 接口）。

用法：
  python scripts/verify_all.py            # 功能验收
  python scripts/verify_all.py --full     # 功能 + 并发 + 压测 + 对账

前置：Redis 与 MySQL 都已启动，python app.py 已在跑。
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _client import BASE, ChatClient, fmt_table, unique_nick, wait_server  # noqa: E402

import requests  # noqa: E402

RESULTS = []


def record(code, name, passed, detail=""):
    RESULTS.append({"编号": code, "验收项": name, "结果": "PASS" if passed else "FAIL", "说明": detail})
    print(f"  [{'PASS' if passed else 'FAIL'}] {code} {name} —— {detail}")


# ---------------------------------------------------------------- F1
def f1_nickname_unique():
    nick = unique_nick("F1_")
    a, b = ChatClient(), ChatClient()
    ok1, r1 = a.login(nick)
    ok2, r2 = b.login(nick)
    passed = ok1 and (not ok2) and r2.status_code == 409
    record("F1", "昵称登录/重复拒绝", passed,
           f"第一次 {r1.status_code} 成功，第二次 {r2.status_code} 被拒")

    # 顶号登录应该能成功
    ok3, r3 = b.login(nick, takeover=True)
    record("F1b", "顶号登录", ok3, f"顶号返回 {r3.status_code}")
    a.logout()
    b.logout()
    return passed and ok3


# ---------------------------------------------------------------- F2
def f2_session():
    c = ChatClient()
    nick = unique_nick("F2_")
    c.login(nick)
    token = c.s.cookies.get("chat_token")
    r1 = c.s.get(f"{BASE}/room", allow_redirects=False)
    has_cookie = bool(token)

    # 删掉令牌（模拟 30 分钟无操作过期）
    c.s.cookies.clear()
    r2 = c.s.get(f"{BASE}/room", allow_redirects=False)
    passed = r1.status_code == 200 and r2.status_code == 302
    record("F2", "会话保持/过期跳登录", passed,
           f"有令牌访问 /room -> {r1.status_code}，删令牌后 -> {r2.status_code}（跳登录页）")
    c2 = ChatClient()
    c2.s.cookies.set("chat_token", "deadbeef")
    r3 = c2.s.get(f"{BASE}/room", allow_redirects=False)
    record("F2b", "伪造令牌被拒", r3.status_code == 302, f"伪造令牌 -> {r3.status_code}")

    # 收尾：用原令牌登出，别把测试用户挂在在线列表里
    if token:
        cleanup = ChatClient()
        cleanup.s.cookies.set("chat_token", token)
        cleanup.logout()
    return passed and has_cookie


# ---------------------------------------------------------------- F3
def f3_first_screen():
    c = ChatClient()
    c.login(unique_nick("F3_"))
    for i in range(30):
        c.send(f"F3 首屏测试 #{i+1} {time.time():.3f}")
    time.sleep(0.3)
    r = c.messages(limit=20).json()
    msgs = r["messages"]
    fields_ok = all({"nickname", "content", "sent_ms"} <= set(m.keys()) for m in msgs)
    passed = len(msgs) == 20 and fields_ok
    record("F3", "进入显示最近 20 条", passed, f"返回 {len(msgs)} 条，字段{'完整' if fields_ok else '缺失'}")
    c.logout()
    return passed


# ---------------------------------------------------------------- F4
def f4_rate_limit():
    c = ChatClient()
    c.login(unique_nick("F4_"))
    content = f"F4 重复内容 {time.time():.3f}"
    r1 = c.send(content)
    r2 = c.send(content)
    j2 = r2.json()
    retry = j2.get("retry_after", 0)
    passed = r1.status_code == 200 and r2.status_code == 429 and 100 <= retry <= 120
    record("F4", "120 秒重复内容拦截", passed,
           f"第一次 {r1.status_code}，第二次 {r2.status_code}，剩余 {retry} 秒")

    long_content = "字" * 501
    r3 = c.send(long_content)
    record("F4b", "超长消息拦截", r3.status_code == 400, f"501 字返回 {r3.status_code}")
    c.logout()
    return passed and r3.status_code == 400


# ---------------------------------------------------------------- F5
def f5_online():
    a = ChatClient()
    b = ChatClient()
    a.login(unique_nick("F5a_"))
    b.login(unique_nick("F5b_"))
    time.sleep(0.3)
    j1 = a.online().json()
    b.logout()
    time.sleep(0.3)
    j2 = a.online().json()
    passed = j1["count"] >= 2 and j2["count"] == j1["count"] - 1
    record("F5", "在线人数与登出清理", passed,
           f"两人在线 {j1['count']} -> 一人登出后 {j2['count']}，成员 {j2['members']}")
    a.logout()
    return passed


# ---------------------------------------------------------------- F6
def f6_pagination():
    c = ChatClient()
    c.login(unique_nick("F6_"))
    for i in range(60):
        c.send(f"F6 分页测试 #{i+1} {time.time():.4f}")
    time.sleep(3.2)   # 等归档落地

    seen, cursor, pages = [], None, 0
    for _ in range(3):
        r = c.history(before_id=cursor, limit=20)
        if not r.ok:
            record("F6", "历史翻页", False, f"接口返回 {r.status_code}")
            return False
        d = r.json()
        seen.extend(m["msg_id"] for m in d["messages"])
        cursor = d["next_cursor"]
        pages += 1
        if not d["has_more"]:
            break

    no_dup = len(seen) == len(set(seen))
    enough = len(seen) >= 60
    record("F6", "历史翻页不重不漏", no_dup and enough,
           f"翻 {pages} 页共 {len(seen)} 条，重复 {len(seen)-len(set(seen))} 条")
    c.logout()
    return no_dup and enough


# ---------------------------------------------------------------- F7
def f7_capacity():
    c = ChatClient()
    c.login(unique_nick("F7_"))
    for i in range(300):
        r = c.send(f"F7 容量测试 #{i+1} {time.time():.4f}")
        if r.status_code != 200:
            record("F7", "容量控制", False, f"第 {i+1} 条发送失败 {r.status_code}")
            return False
    time.sleep(0.5)
    st = c.status().json()
    hot_len = st["redis"]["hot_len"]
    # 历史必须还能查到比热窗口更早的消息
    h = c.history(limit=20).json()
    passed = hot_len <= 200 and h.get("ok") and len(h["messages"]) > 0
    record("F7", "热窗口 ≤200 且历史可查", passed,
           f"热窗口 {hot_len} 条，历史接口返回 {len(h.get('messages', []))} 条")
    c.logout()
    return passed


def main():
    if not wait_server():
        print("服务没起来，先运行 python app.py")
        return 1

    full = "--full" in sys.argv
    print("=" * 70)
    print("功能验收 F1~F7")
    print("=" * 70)
    ok = []
    ok.append(f1_nickname_unique())
    ok.append(f2_session())
    ok.append(f3_first_screen())
    ok.append(f4_rate_limit())
    ok.append(f5_online())
    ok.append(f6_pagination())
    ok.append(f7_capacity())

    print()
    print(fmt_table(["编号", "验收项", "结果", "说明"],
                    [[r["编号"], r["验收项"], r["结果"], r["说明"]] for r in RESULTS]))

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test_output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "verify_all.json"), "w", encoding="utf-8") as f:
        json.dump(RESULTS, f, ensure_ascii=False, indent=2)

    all_pass = all(r["结果"] == "PASS" for r in RESULTS)
    print(f"\n整体：{'全部通过' if all_pass else '存在未通过项'}（{sum(1 for r in RESULTS if r['结果']=='PASS')}/{len(RESULTS)}）")

    if full:
        import subprocess
        for script in ["check_layering.py", "reconcile.py", "test_concurrency.py", "test_latency.py"]:
            print("\n" + "=" * 70)
            print(f"运行 {script}")
            print("=" * 70)
            subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), script)])

    return 0 if all_pass else 2


if __name__ == "__main__":
    sys.exit(main())
