# -*- coding: utf-8 -*-
"""N1 并发正确性 + F1 昵称唯一 + F4 限流准确性。

三个实验：
  A. 10 线程 × 10 轮，同一昵称同时登录 -> 每轮只能有 1 个成功
  B. 10 线程 × 10 轮，同一昵称同时发相同内容 -> 每轮只能有 1 条被接受
  C. 10 个不同昵称同时发相同内容 -> 应全部接受（说明限流是按昵称隔离的）

用法：python scripts/test_concurrency.py
"""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _client import ChatClient, fmt_table, unique_nick, wait_server  # noqa: E402

THREADS = 10
ROUNDS = 10


def experiment_a():
    """同一昵称并发登录：每轮只允许 1 个成功。"""
    rows = []
    total_ok = 0
    for rnd in range(1, ROUNDS + 1):
        nick = unique_nick(f"A{rnd}_")
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(THREADS)

        def worker():
            c = ChatClient()
            barrier.wait()
            ok, resp = c.login(nick)
            with lock:
                results.append((ok, resp.status_code))

        ts = [threading.Thread(target=worker) for _ in range(THREADS)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

        ok_cnt = sum(1 for ok, _ in results if ok)
        total_ok += ok_cnt
        rows.append((f"第 {rnd} 轮", THREADS, ok_cnt, THREADS - ok_cnt,
                     "PASS" if ok_cnt == 1 else "FAIL"))
    return rows, total_ok


def experiment_b():
    """同一昵称并发发相同内容：120 秒窗口内只允许 1 条。"""
    rows = []
    all_pass = True
    for rnd in range(1, ROUNDS + 1):
        nick = unique_nick(f"B{rnd}_")
        boss = ChatClient()
        ok, _ = boss.login(nick)
        if not ok:
            rows.append((f"第 {rnd} 轮", "-", "-", "-", "登录失败"))
            all_pass = False
            continue

        content = f"并发限流测试 第{rnd}轮 {int(time.time()*1000)}"
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(THREADS)

        def worker():
            barrier.wait()
            r = boss.send(content)
            with lock:
                results.append(r.status_code)

        ts = [threading.Thread(target=worker) for _ in range(THREADS)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

        accepted = sum(1 for c in results if c == 200)
        rejected = sum(1 for c in results if c == 429)
        good = accepted == 1 and rejected == THREADS - 1
        all_pass = all_pass and good
        rows.append((f"第 {rnd} 轮", accepted, rejected, THREADS,
                     "PASS" if good else "FAIL"))
    return rows, all_pass


def experiment_c():
    """10 个不同昵称发相同内容：应全部接受。"""
    content = f"跨昵称隔离测试 {int(time.time()*1000)}"
    clients = []
    for i in range(THREADS):
        c = ChatClient()
        ok, _ = c.login(unique_nick(f"C{i}_"))
        if ok:
            clients.append(c)

    codes = []
    lock = threading.Lock()
    barrier = threading.Barrier(len(clients))

    def worker(c):
        barrier.wait()
        r = c.send(content)
        with lock:
            codes.append(r.status_code)

    ts = [threading.Thread(target=worker, args=(c,)) for c in clients]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    accepted = sum(1 for c in codes if c == 200)
    ok = accepted == THREADS
    return [(THREADS, accepted, THREADS - accepted, "PASS" if ok else "FAIL")], ok


def main():
    if not wait_server():
        print("服务没起来，先运行 python app.py")
        return 1

    print("=" * 70)
    print("实验 A：同一昵称并发登录（10 线程 × 10 轮）")
    print("=" * 70)
    rows_a, total_ok = experiment_a()
    print(fmt_table(["轮次", "并发数", "成功", "被拒", "结果"], rows_a))

    print()
    print("=" * 70)
    print("实验 B：同一昵称并发发相同内容（10 线程 × 10 轮，120 秒去重窗口）")
    print("=" * 70)
    rows_b, pass_b = experiment_b()
    print(fmt_table(["轮次", "被接受", "429 被拒", "并发数", "结果"], rows_b))

    print()
    print("=" * 70)
    print("实验 C：10 个不同昵称发相同内容（限流应按昵称隔离）")
    print("=" * 70)
    rows_c, pass_c = experiment_c()
    print(fmt_table(["并发数", "被接受", "被拒", "结果"], rows_c))

    pass_a = total_ok == ROUNDS
    summary = {
        "A_并发登录": {"轮数": ROUNDS, "总成功次数": total_ok, "结果": "PASS" if pass_a else "FAIL"},
        "B_并发限流": {"轮数": ROUNDS, "结果": "PASS" if pass_b else "FAIL"},
        "C_跨昵称隔离": {"结果": "PASS" if pass_c else "FAIL"},
    }
    print()
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "test_output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "test_concurrency.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "A": rows_a, "B": rows_b, "C": rows_c},
                  f, ensure_ascii=False, indent=2)
    print(f"\n结果已写入 test_output/test_concurrency.json")

    return 0 if (pass_a and pass_b and pass_c) else 2


if __name__ == "__main__":
    sys.exit(main())
