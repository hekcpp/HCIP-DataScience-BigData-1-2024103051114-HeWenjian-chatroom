# -*- coding: utf-8 -*-
"""A1 静态检查：视图层不允许出现任何存储客户端调用。

答辩时现场跑一下，比嘴上说「我分层了」有说服力。
用法：python scripts/check_layering.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEW_DIR = os.path.join(ROOT, "chatroom", "views")

FORBIDDEN = [
    (re.compile(r"^\s*import\s+redis\b", re.M), "import redis"),
    (re.compile(r"^\s*import\s+pymysql\b", re.M), "import pymysql"),
    (re.compile(r"from\s+\.\.storage"), "from ..storage"),
    (re.compile(r"redis_client"), "redis_client"),
    (re.compile(r"get_pool\("), "get_pool("),
    (re.compile(r"\.r\.(get|set|lpush|sadd|hset)\("), "直接调用 Redis 命令"),
]


def main():
    problems = []
    files = sorted(f for f in os.listdir(VIEW_DIR) if f.endswith(".py"))
    for fn in files:
        path = os.path.join(VIEW_DIR, fn)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        for pattern, label in FORBIDDEN:
            for m in pattern.finditer(src):
                line_no = src[:m.start()].count("\n") + 1
                problems.append(f"{fn}:{line_no}  命中「{label}」")

    print("=" * 66)
    print("约束 A1 检查：视图层不得出现存储客户端调用")
    print("=" * 66)
    print("扫描文件：", ", ".join(files))
    if problems:
        print("\n发现违规：")
        for p in problems:
            print("  ✘", p)
        print(f"\n结果：FAIL（{len(problems)} 处）")
        return 2
    print("\n结果：PASS —— 视图层只调用 chatroom.core 暴露的服务，")
    print("      没有出现任何 redis / pymysql / 连接池的直接引用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
