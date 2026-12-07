# -*- coding: utf-8 -*-
"""应用入口。

启动前自检 Redis / MySQL，连不上就直接把原因打出来，别让学生对着白屏猜。
"""
import sys

from chatroom import create_app
from chatroom.storage import redis_client
from config import Config

app = create_app()


def preflight():
    print("=" * 62)
    print("  Redis 实时聊天室  ·  分层单体 + 旁路缓存 + 热冷分层")
    print("=" * 62)

    ok_redis = redis_client.ping()
    print(f"  Redis {Config.REDIS_HOST}:{Config.REDIS_PORT}  "
          f"{'✔ 已连接' if ok_redis else '✘ 未连接'}")

    from chatroom import core
    ok_mysql = False
    try:
        ok_mysql = core.ps().pool.health(force=True)
    except Exception as e:
        print(f"  MySQL 健康检查异常：{e}")
    print(f"  MySQL {Config.MYSQL_HOST}:{Config.MYSQL_PORT}/{Config.MYSQL_DB}  "
          f"{'✔ 已连接' if ok_mysql else '✘ 未连接（将进入降级模式）'}")
    print("-" * 62)
    if not ok_redis:
        print("  ! Redis 没起来，实时层无法工作。先运行：")
        print(r"    D:\NoSQL\redis\redis-server.exe")
        print("  然后重新启动本程序。")
    if not ok_mysql:
        print("  ! MySQL 不可用：仍可收发消息，但历史翻查与审计会降级。")
        print("    检查服务 MySQL80 是否在运行，账号密码见 .env 或 config.py")
    print("=" * 62)
    return ok_redis, ok_mysql


if __name__ == "__main__":
    ok_redis, _ = preflight()
    if not ok_redis and "--force" not in sys.argv:
        print("\n  已退出。若仍要启动（页面会显示 503 提示），加参数 --force")
        sys.exit(1)
    print(f"  打开浏览器访问： http://127.0.0.1:{app.config.get('PORT', 5000)}")
    app.run(host="127.0.0.1", port=app.config.get("PORT", 5000),
            threaded=True, use_reloader=False, debug=False)
