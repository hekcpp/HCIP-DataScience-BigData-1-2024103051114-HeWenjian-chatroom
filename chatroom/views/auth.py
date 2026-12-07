# -*- coding: utf-8 -*-
"""视图层：登录 / 登出。只做页面渲染、Cookie 下发与读取、表单校验提示。"""
import re

from flask import (Blueprint, abort, flash, make_response, redirect,
                   render_template, request, url_for)

from config import Config
from .. import core

bp = Blueprint("auth", __name__)

COOKIE_NAME = "chat_token"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def client_ip() -> str:
    return request.headers.get("X-Forwarded-For", request.remote_addr or "0.0.0.0").split(",")[0].strip()


def current_user():
    """读 Cookie -> 校验令牌。Redis 不可用时抛 503，不静默放行。"""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None, None
    try:
        data = core.rt().load_session(token)
    except Exception:
        abort(503, "实时状态层（Redis）不可用，请先启动 Redis 后刷新页面")
    return data, token


def validate_nickname(raw: str):
    """返回 (昵称, 错误提示)。昵称即账号，1~32 字符，不允许控制字符。"""
    nick = (raw or "").strip()
    if not nick:
        return None, "请输入昵称"
    if len(nick) < Config.MIN_NICK_LEN:
        return None, "昵称至少 1 个字符"
    if len(nick) > Config.MAX_NICK_LEN:
        return None, f"昵称最长 {Config.MAX_NICK_LEN} 个字符"
    if _CTRL.search(nick):
        return None, "昵称不能包含控制字符"
    return nick, None


@bp.route("/")
def index():
    data, _ = current_user()
    if data:
        return redirect(url_for("room.room"))
    return redirect(url_for("auth.login"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        data, _ = current_user()
        if data:
            return redirect(url_for("room.room"))
        return render_template("login.html", error=None, occupied=False, nickname="")

    raw = request.form.get("nickname", "")
    takeover = request.form.get("takeover") == "1"
    nick, err = validate_nickname(raw)
    if err:
        return render_template("login.html", error=err, occupied=False, nickname=raw), 400

    try:
        res = core.rt().claim_session(nick, client_ip(), takeover=takeover)
    except Exception:
        abort(503, "实时状态层（Redis）不可用，请先启动 Redis 后刷新页面")

    if not res["ok"]:
        return render_template("login.html", error=res["reason"], occupied=True,
                               nickname=nick), 409

    # 账号落库（持久层）。MySQL 挂了也要能进聊天室 —— 降级放行，页面顶部提示
    degraded = False
    try:
        core.ps().ensure_account(nick)
    except Exception:
        core.ps().mark_down()
        # 记进账号待写集合，MySQL 恢复后由归档线程自动补写，避免两库出现缺口
        try:
            core.rt().enqueue_account(nick)
        except Exception:
            pass
        degraded = True

    core.ps().write_audit(nick, "login", client_ip())

    resp = make_response(redirect(url_for("room.room")))
    resp.set_cookie(COOKIE_NAME, res["token"], httponly=True, samesite="Lax",
                    max_age=Config.SESSION_TTL)
    if degraded:
        flash("持久层（MySQL）当前不可用，已降级：仍可收发消息，历史消息暂不可查", "warn")
    return resp


@bp.route("/logout")
def logout():
    token = request.cookies.get(COOKIE_NAME)
    nick = None
    try:
        nick = core.rt().drop_session(token)
    except Exception:
        pass
    if nick:
        core.ps().write_audit(nick, "logout", client_ip())
    resp = make_response(redirect(url_for("auth.login")))
    resp.delete_cookie(COOKIE_NAME)
    return resp
