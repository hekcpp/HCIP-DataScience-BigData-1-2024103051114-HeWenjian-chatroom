# -*- coding: utf-8 -*-
"""N2 响应时间 + N3 落地时延。

做法：
  1. 连续发 N 条消息，逐条记录 POST 耗时，算 P50/P95/P99；
  2. 把前 100 条和后 100 条分开统计，证明「不随历史量增长」；
  3. 发送后轮询 /api/status 的 MySQL 计数，测出消息真正落库的时延；
  4. 顺便测一次历史翻页耗时。

用法：python scripts/test_latency.py [N]
"""
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _client import ChatClient, fmt_table, unique_nick, wait_server  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000


def pct(data, p):
    if not data:
        return 0.0
    data = sorted(data)
    idx = min(len(data) - 1, int(len(data) * p))
    return data[idx]


def main():
    if not wait_server():
        print("服务没起来，先运行 python app.py")
        return 1

    c = ChatClient()
    ok, _ = c.login(unique_nick("L_"))
    if not ok:
        print("登录失败")
        return 1
    nick = c.nickname
    print(f"测试昵称：{nick}，计划发送 {N} 条")

    base_count = None
    st = c.status()
    if st.ok and st.json().get("mysql_counts"):
        base_count = st.json()["mysql_counts"]["message"]

    lat, fails = [], 0
    t_start = time.time()
    for i in range(N):
        content = f"压测消息 #{i+1} {time.time():.3f}"
        t0 = time.perf_counter()
        r = c.send(content)
        dt = (time.perf_counter() - t0) * 1000
        if r.status_code == 200:
            lat.append(dt)
        else:
            fails += 1
            if fails <= 3:
                print(f"  第 {i+1} 条失败：{r.status_code} {r.text[:120]}")
    total_s = time.time() - t_start

    head = lat[:100]
    tail = lat[-100:]
    rows = [
        ("全部", len(lat), f"{pct(lat,.5):.1f}", f"{pct(lat,.95):.1f}", f"{pct(lat,.99):.1f}",
         f"{max(lat):.1f}"),
        ("前 100 条", len(head), f"{pct(head,.5):.1f}", f"{pct(head,.95):.1f}", f"{pct(head,.99):.1f}",
         f"{max(head):.1f}"),
        ("后 100 条", len(tail), f"{pct(tail,.5):.1f}", f"{pct(tail,.95):.1f}", f"{pct(tail,.99):.1f}",
         f"{max(tail):.1f}"),
    ]
    print()
    print(fmt_table(["区间", "样本", "P50(ms)", "P95(ms)", "P99(ms)", "Max(ms)"], rows))
    print(f"\n吞吐：{len(lat)/total_s:.0f} 条/秒，失败 {fails} 条")

    # ---- N3 落地时延 ----
    print("\n等待归档落地…")
    landed, elapsed = None, None
    t_wait = time.time()
    expect = (base_count or 0) + len(lat)
    while time.time() - t_wait < 10:
        st = c.status()
        if st.ok:
            mc = st.json().get("mysql_counts")
            if mc and base_count is not None and mc["message"] >= expect:
                landed = mc["message"]
                elapsed = (time.time() - t_wait) * 1000
                break
        time.sleep(0.1)
    if elapsed is None:
        st = c.status()
        mc = st.json().get("mysql_counts") if st.ok else None
        landed = mc["message"] if mc else None
        elapsed = (time.time() - t_wait) * 1000

    st = c.status()
    lag = st.json().get("archive_lag_ms", {}) if st.ok else {}
    print(fmt_table(["指标", "数值"], [
        ("MySQL 消息总数（发送前）", base_count),
        ("MySQL 消息总数（现在）", landed),
        ("本批应落库", len(lat)),
        ("最后一条落库总耗时(ms)", f"{elapsed:.0f}"),
        ("服务端记录 发送->落库 P50(ms)", lag.get("p50")),
        ("服务端记录 发送->落库 P95(ms)", lag.get("p95")),
        ("服务端记录 发送->落库 Max(ms)", lag.get("max")),
    ]))

    # ---- 历史翻页耗时 ----
    hist = []
    cursor = None
    for _ in range(3):
        t0 = time.perf_counter()
        r = c.history(before_id=cursor, limit=20)
        hist.append((time.perf_counter() - t0) * 1000)
        if r.ok:
            cursor = r.json().get("next_cursor")
    print(f"历史翻页 3 次耗时：{[f'{h:.1f}' for h in hist]} ms")

    n2_pass = pct(lat, .95) <= 100
    n3_pass = (lag.get("p95") or 0) <= 3000
    summary = {
        "N2_发送P95": {"值": round(pct(lat, .95), 2), "阈值": 100, "结果": "PASS" if n2_pass else "FAIL"},
        "N2_前100条P95": round(pct(head, .95), 2),
        "N2_后100条P95": round(pct(tail, .95), 2),
        "N3_落地P95": {"值": lag.get("p95"), "阈值": 3000, "结果": "PASS" if n3_pass else "FAIL"},
        "吞吐_条每秒": round(len(lat) / total_s, 1),
    }
    print()
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test_output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "test_latency.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows, "fails": fails,
                   "history_ms": hist, "n": len(lat)}, f, ensure_ascii=False, indent=2)
    print("\n结果已写入 test_output/test_latency.json")
    return 0 if (n2_pass and n3_pass and fails == 0) else 2


if __name__ == "__main__":
    sys.exit(main())
