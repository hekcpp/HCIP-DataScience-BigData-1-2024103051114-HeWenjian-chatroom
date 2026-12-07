# -*- coding: utf-8 -*-
"""视图层：聊天室页面与接口。

约束 A1：本文件不出现任何 redis / pymysql 调用，一切经由 services。
"""
import time
import uuid

from flask import (Blueprint, abort, flash, jsonify, redirect, render_template,
                   request, url_for)

from config import Config
from .. import core
from .auth import current_user

bp = Blueprint("room", __name__)


def _require_login():
    data, token = current_user()
    if not data:
        return None, None
    return data, token


def _degraded_flags():
    """持久层是否可用。前端据此显示降级横幅。"""
    try:
        return not core.ps().healthy()
    except Exception:
        return True


@bp.route("/room")
def room():
    data, _ = _require_login()
    if not data:
        return redirect(url_for("auth.login"))
    degraded = _degraded_flags()
    if degraded:
        flash("持久层（MySQL）不可用，已进入降级模式：可聊天，历史消息与在线留痕暂不可用", "warn")
    resp = render_template("room.html", nickname=data["nickname"], degraded=degraded,
                           max_len=Config.MAX_CONTENT_LEN, page_size=Config.PAGE_SIZE)
    return resp


# ---------------------------------------------------------------------------
# 路径 3：读热消息 —— 先读 Redis 热窗口，为空才回源 MySQL（且只回填 200 条）
# ---------------------------------------------------------------------------
@bp.route("/api/messages")
def api_messages():
    data, _ = _require_login()
    if not data:
        return jsonify({"ok": False, "error": "未登录或会话已过期", "need_login": True}), 401

    rt = core.rt()
    limit = min(int(request.args.get("limit", Config.PAGE_SIZE)), 100)
    try:
        msgs, total = rt.read_hot(limit)
    except Exception:
        abort(503, "实时状态层（Redis）不可用")

    source = "redis"
    if not msgs:
        # 旁路缓存未命中（冷启动 / Redis 被清空）：只回填最近 200 条，绝不灌全量
        source = "mysql"
        try:
            if core.ps().healthy():
                recent = core.ps().fetch_recent(Config.HOT_WINDOW_SIZE)
                if recent:
                    rt.rebuild_hot(recent)
                    msgs, total = rt.read_hot(limit)
        except Exception:
            core.ps().mark_down()

    rt.touch_active(data["nickname"])
    return jsonify({
        "ok": True,
        "source": source,
        "messages": list(reversed(msgs)),     # 转成时间正序，前端直接渲染
        "hot_total": total,
        "online": rt.online_count(),
        "online_list": rt.online_members(),
        "degraded": _degraded_flags(),
    })


# ---------------------------------------------------------------------------
# 路径 2：发送消息 —— 限流 -> 计数 -> 写热窗口 -> 入归档队列 -> 立即返回成功
# ---------------------------------------------------------------------------
@bp.route("/api/messages", methods=["POST"])
def api_send():
    data, _ = _require_login()
    if not data:
        return jsonify({"ok": False, "error": "未登录或会话已过期", "need_login": True}), 401

    payload = request.get_json(silent=True) or {}
    content = (payload.get("content") or "").strip()
    if not content:
        return jsonify({"ok": False, "error": "消息不能为空"}), 400
    if len(content) > Config.MAX_CONTENT_LEN:
        return jsonify({"ok": False, "error": f"单条消息不能超过 {Config.MAX_CONTENT_LEN} 字",
                        "length": len(content)}), 400

    rt = core.rt()
    nick = data["nickname"]

    # 1) 刷屏判定（单条 SET NX EX，原子）
    accepted, remain = rt.try_accept_content(nick, content)
    if not accepted:
        return jsonify({"ok": False, "error": "相同内容发送过于频繁，请稍后再试",
                        "retry_after": remain, "code": "DUPLICATE_CONTENT"}), 429

    # 2) 组装消息体（msg_id 就是幂等键，Redis 与 MySQL 共用同一个值）
    msg = {
        "msg_id": str(uuid.uuid4()),
        "nickname": nick,
        "seq": rt.next_seq(nick),
        "content": content,
        "sent_ms": int(time.time() * 1000),
    }

    # 3) 写热窗口（并裁剪到 200 条）+ 压入归档队列（写后异步落库）
    rt.push_hot(msg)
    rt.enqueue_archive(msg)
    rt.touch_active(nick)

    return jsonify({"ok": True, "message": msg, "degraded": _degraded_flags()})


# ---------------------------------------------------------------------------
# 路径 4：读历史消息 —— 只走 MySQL，游标分页，绝不走缓存
# ---------------------------------------------------------------------------
@bp.route("/api/history")
def api_history():
    data, _ = _require_login()
    if not data:
        return jsonify({"ok": False, "error": "未登录或会话已过期", "need_login": True}), 401

    before_id = request.args.get("before_id", type=int)
    limit = min(int(request.args.get("limit", Config.PAGE_SIZE)), 100)

    if not core.ps().healthy():
        return jsonify({"ok": False, "degraded": True,
                        "error": "持久层（MySQL）不可用，历史消息暂不可查"}), 503
    try:
        msgs, has_more, cursor = core.ps().fetch_history(before_id, limit)
    except Exception:
        core.ps().mark_down()
        return jsonify({"ok": False, "degraded": True,
                        "error": "持久层（MySQL）不可用，历史消息暂不可查"}), 503

    core.rt().touch_active(data["nickname"])
    return jsonify({
        "ok": True,
        "messages": list(reversed(msgs)),      # 新->旧 取回来，转成时间正序给前端
        "has_more": has_more,
        "next_cursor": cursor,
        "page_size": limit,
    })


# ---------------------------------------------------------------------------
# 路径 5：在线用户 / 心跳
# ---------------------------------------------------------------------------
@bp.route("/api/online")
def api_online():
    data, _ = _require_login()
    if not data:
        return jsonify({"ok": False, "error": "未登录", "need_login": True}), 401
    rt = core.rt()
    return jsonify({"ok": True, "count": rt.online_count(), "members": rt.online_members()})


@bp.route("/api/ping", methods=["POST"])
def api_ping():
    data, _ = _require_login()
    if not data:
        return jsonify({"ok": False, "error": "未登录", "need_login": True}), 401
    rt = core.rt()
    rt.touch_active(data["nickname"])
    return jsonify({"ok": True, "online": rt.online_count(), "degraded": _degraded_flags()})


# ---------------------------------------------------------------------------
# 运维/答辩用：一眼看清两库状态
# ---------------------------------------------------------------------------
@bp.route("/status")
def status_page():
    """给人看的状态页。原始 JSON 留在 /api/status，给脚本和 curl 用。"""
    data, _ = _require_login()
    if not data:
        return redirect(url_for("auth.login"))
    return render_template("status.html", nickname=data["nickname"])


@bp.route("/api/status")
def api_status():
    rt = core.rt()
    ps = core.ps()
    from ..services import archiver as bg
    arch = bg.get_background().get("archiver")
    out = {
        "ok": True,
        "redis": rt.stats(),
        "mysql_healthy": ps.healthy(),
        "mysql": ps.pool.stats,
        "archive_lag_ms": ps.lag_stats,
        "archiver": arch.stats if arch else {},
    }
    try:
        out["mysql_counts"] = {
            "account": ps.account_count(),
            "message": ps.message_count(),
            "audit": ps.audit_count(),
        }
    except Exception:
        out["mysql_counts"] = None
    return jsonify(out)
