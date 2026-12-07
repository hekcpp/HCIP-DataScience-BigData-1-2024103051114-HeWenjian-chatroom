# -*- coding: utf-8 -*-
"""归档机制 与 在线状态清理。

归档 = 写后异步落库（Write-Behind）：
  发送请求只写 Redis；本线程每 0.5 秒把待写队列里的消息批量写进 MySQL。
  可靠队列用 RPOPLPUSH（待写 -> 处理中），进程被杀时消息仍在「处理中」队列，
  下次启动 requeue 回待写队列，配合 msg_id 唯一索引做幂等，重复写必被丢弃。
"""
import json
import threading
import time

from config import Config


class Archiver(threading.Thread):
    def __init__(self, realtime, persist):
        super().__init__(name="archiver", daemon=True)
        self.rt = realtime
        self.persist = persist
        self._stop = threading.Event()
        self.archived = 0
        self.failed = 0
        self.accounts_written = 0
        self.last_error = ""
        self.last_run_ms = 0

    def stop(self):
        self._stop.set()

    def _flush_accounts(self):
        """把降级期间压在 Redis 里的新昵称补写进 account 表。"""
        nicks = self.rt.pop_account_batch(100)
        if not nicks:
            return
        try:
            for n in nicks:
                self.persist.ensure_account(n)
            self.accounts_written += len(nicks)
        except Exception:
            for n in nicks:
                self.rt.nack_account(n)
            raise

    def run(self):
        # 上次进程被杀时留在「处理中」的消息，先回灌，避免漏归档
        try:
            moved = self.rt.requeue_processing_on_boot()
            if moved:
                print(f"[archiver] 启动回灌 {moved} 条未确认消息")
        except Exception as e:
            print(f"[archiver] 回灌失败：{e}")

        backoff = 0.0
        while not self._stop.is_set():
            # 先补写降级期间欠下的账号，再处理消息归档
            try:
                self._flush_accounts()
            except Exception as e:
                self.last_error = f"账号补写失败 {type(e).__name__}: {e}"
                self.persist.mark_down()
                time.sleep(1.0)
                continue

            batch = self.rt.pop_archive_batch(Config.ARCHIVE_BATCH)
            if not batch:
                time.sleep(Config.ARCHIVE_INTERVAL)
                continue
            msgs, raw = [], []
            for item in batch:
                try:
                    msgs.append(json.loads(item))
                    raw.append(item)
                except Exception:
                    self.rt.ack_archive([item])      # 坏数据直接丢弃，不阻塞队列
            if not msgs:
                continue
            try:
                inserted = self.persist.bulk_archive(msgs)
                self.rt.ack_archive(raw)
                self.archived += inserted
                self.last_run_ms = int(time.time() * 1000)
                backoff = 0.0
            except Exception as e:
                self.failed += 1
                self.last_error = f"{type(e).__name__}: {e}"
                self.persist.mark_down()             # 立刻置降级，前端马上能看到提示
                self.rt.nack_archive(raw)
                backoff = min(backoff * 2 or 0.5, 5.0)
                time.sleep(backoff)

    @property
    def stats(self):
        return {
            "archived_total": self.archived,
            "failed_batches": self.failed,
            "accounts_written": self.accounts_written,
            "last_error": self.last_error,
            "last_run_ms": self.last_run_ms,
        }


class OnlineSweeper(threading.Thread):
    """每 60 秒扫一次活跃时间映射，10 分钟没动静的从在线集合移除（F5）。"""

    def __init__(self, realtime):
        super().__init__(name="sweeper", daemon=True)
        self.rt = realtime
        self._stop = threading.Event()
        self.swept = 0

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                self.swept += self.rt.sweep_offline()
            except Exception:
                pass
            self._stop.wait(Config.SWEEP_INTERVAL)


_bg = {}


def start_background(realtime, persist):
    """由 app 工厂调用，保证只启动一次。"""
    if _bg.get("archiver") and _bg["archiver"].is_alive():
        return _bg
    a = Archiver(realtime, persist)
    s = OnlineSweeper(realtime)
    a.start()
    s.start()
    _bg["archiver"] = a
    _bg["sweeper"] = s
    return _bg


def get_background():
    return _bg
