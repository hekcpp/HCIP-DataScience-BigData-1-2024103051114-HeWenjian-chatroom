# -*- coding: utf-8 -*-
"""应用工厂。"""
import os

from flask import Flask, jsonify, render_template, request

from config import Config
from . import core
from .services import archiver as bg


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    app.json.ensure_ascii = False

    from .views.auth import bp as auth_bp
    from .views.room import bp as room_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(room_bp)

    # 后台线程：归档 + 在线清理。只在主进程启动（避免 debug 重载器起两份）
    if os.getenv("WERKZEUG_RUN_MAIN") != "true" or not app.debug:
        try:
            bg.start_background(core.rt(), core.ps())
        except Exception as e:      # Redis 没起来时也要能打开页面看报错
            print(f"[boot] 后台线程启动失败：{e}")

    @app.errorhandler(503)
    def _503(e):
        msg = getattr(e, "description", "服务暂时不可用")
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": msg, "degraded": True}), 503
        return render_template("error.html", message=msg), 503

    @app.errorhandler(404)
    def _404(e):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "接口不存在"}), 404
        return render_template("error.html", message="页面不存在"), 404

    @app.errorhandler(500)
    def _500(e):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "服务器内部错误"}), 500
        return render_template("error.html", message="服务器内部错误"), 500

    return app
