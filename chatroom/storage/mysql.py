# -*- coding: utf-8 -*-
"""MySQL 连接（持久事实层）。

两点设计说明（答辩会被问）：
1. 用轻量连接池而不是每次 connect：发送接口 P95 要求 <100ms，建连就要几十毫秒。
2. 健康检查结果缓存 3 秒：MySQL 挂掉时如果每个请求都去试探，会把 3 秒的连接超时
   叠加到每个请求上，页面直接卡死；缓存后故障请求能立刻走降级分支。
"""
import queue
import threading
import time
from contextlib import contextmanager

import pymysql
from pymysql.cursors import DictCursor

from config import Config


class MySQLPool:
    def __init__(self, size=None):
        self.size = size or Config.MYSQL_POOL_SIZE
        self._idle = queue.LifoQueue(maxsize=self.size)
        self._lock = threading.Lock()
        self._healthy = None          # None=未知 True=健康 False=不可用
        self._checked_at = 0.0
        self._stat_errors = 0
        self._stat_reconnects = 0

    # ---------------- 连接管理 ----------------
    def _new_conn(self):
        return pymysql.connect(
            host=Config.MYSQL_HOST,
            port=Config.MYSQL_PORT,
            user=Config.MYSQL_USER,
            password=Config.MYSQL_PASSWORD,
            database=Config.MYSQL_DB,
            charset="utf8mb4",
            cursorclass=DictCursor,
            # 关键：默认 autocommit=True。否则一条只读 SELECT 也会隐式开启事务，
            # 连接还回池子后事务一直挂着，持有元数据锁，连 DROP DATABASE 都会被堵住。
            # 需要原子性的批量写由下面的 cursor(commit=True) 显式 begin/commit。
            autocommit=True,
            connect_timeout=Config.MYSQL_CONNECT_TIMEOUT,
            read_timeout=10,
            write_timeout=10,
        )

    def _acquire(self):
        try:
            conn = self._idle.get_nowait()
        except queue.Empty:
            return self._new_conn()
        try:
            conn.ping(reconnect=True)
            self._stat_reconnects += 1
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            return self._new_conn()

    def _release(self, conn):
        try:
            if conn.open:
                self._idle.put_nowait(conn)
                return
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass

    @contextmanager
    def cursor(self, commit=False):
        """with pool.cursor(commit=True) as cur: ...

        commit=True 时显式开事务，保证一批写在同一个事务里；
        否则走 autocommit，只读查询不会留下悬挂事务。
        """
        conn = self._acquire()
        cur = None
        try:
            if commit:
                conn.begin()
            cur = conn.cursor()
            yield cur
            if commit:
                conn.commit()
        except Exception:
            if commit:
                try:
                    conn.rollback()
                except Exception:
                    pass
            self._stat_errors += 1
            raise
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            self._release(conn)

    # ---------------- 健康检查（带缓存，供降级分支使用） ----------------
    def health(self, force=False) -> bool:
        now = time.time()
        if (not force) and self._healthy is not None and (now - self._checked_at) < Config.DEGRADE_CACHE_TTL:
            return self._healthy
        ok = True
        try:
            with self.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        except Exception:
            ok = False
        with self._lock:
            self._healthy = ok
            self._checked_at = now
        return ok

    def mark_down(self):
        """某次操作已经明确失败时，立刻把健康标记置为不可用，后续请求不再白等超时。"""
        with self._lock:
            self._healthy = False
            self._checked_at = time.time()

    @property
    def stats(self):
        return {
            "idle": self._idle.qsize(),
            "size": self.size,
            "errors": self._stat_errors,
            "reconnects": self._stat_reconnects,
            "healthy": self._healthy,
        }


_pool = None


def get_pool() -> MySQLPool:
    global _pool
    if _pool is None:
        _pool = MySQLPool()
    return _pool
