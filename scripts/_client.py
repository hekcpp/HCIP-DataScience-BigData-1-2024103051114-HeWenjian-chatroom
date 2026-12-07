# -*- coding: utf-8 -*-
"""测试脚本共用的 HTTP 客户端（走真实接口，不绕过后端逻辑）。"""
import os
import sys
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

BASE = os.getenv("CHAT_BASE_URL", "http://127.0.0.1:5000")


class ChatClient:
    def __init__(self, nickname=None):
        self.s = requests.Session()
        self.nickname = nickname
        self.token = None

    # ---------------- 登录 / 登出 ----------------
    def login(self, nickname, takeover=False):
        data = {"nickname": nickname}
        if takeover:
            data["takeover"] = "1"
        r = self.s.post(f"{BASE}/login", data=data, allow_redirects=False, timeout=10)
        ok = r.status_code in (302, 303)
        if ok:
            self.nickname = nickname
            self.token = self.s.cookies.get("chat_token")
        return ok, r

    def logout(self):
        return self.s.get(f"{BASE}/logout", allow_redirects=False, timeout=10)

    # ---------------- 业务接口 ----------------
    def send(self, content):
        return self.s.post(f"{BASE}/api/messages", json={"content": content}, timeout=15)

    def messages(self, limit=20):
        return self.s.get(f"{BASE}/api/messages", params={"limit": limit}, timeout=10)

    def history(self, before_id=None, limit=20):
        params = {"limit": limit}
        if before_id:
            params["before_id"] = before_id
        return self.s.get(f"{BASE}/api/history", params=params, timeout=10)

    def online(self):
        return self.s.get(f"{BASE}/api/online", timeout=10)

    def ping(self):
        return self.s.post(f"{BASE}/api/ping", timeout=10)

    def status(self):
        return self.s.get(f"{BASE}/api/status", timeout=10)


def unique_nick(prefix="测试"):
    """每次跑测试都换昵称，避免和上次留下的账号冲突。"""
    return f"{prefix}{int(time.time() * 1000) % 100000000}"


def wait_server(timeout=10):
    """等 Flask 起来，避免脚本比服务快。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            requests.get(f"{BASE}/login", timeout=2)
            return True
        except Exception:
            time.sleep(0.3)
    return False


def fmt_table(headers, rows):
    """极简表格打印（不引第三方库）。"""
    widths = [len(str(h)) for h in headers]
    for row in rows:
        for i, c in enumerate(row):
            widths[i] = max(widths[i], len(str(c)))
    line = "-+-".join("-" * w for w in widths)
    out = [" | ".join(str(h).ljust(widths[i]) for i, h in enumerate(headers)), line]
    for row in rows:
        out.append(" | ".join(str(c).ljust(widths[i]) for i, c in enumerate(row)))
    return "\n".join(out)
