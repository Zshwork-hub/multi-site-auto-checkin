"""服务版本、更新检查与后台备份。只在管理员主动检查时查询公开发布元数据。"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import logging
import os
import re
import sqlite3
from threading import Lock
import time

import requests

from .recovery import BackupVault, RecoveryError

VERSION = os.getenv("CHECKIN_BUILD_VERSION") or "checkin-v0.6.0"
RELEASE_API = "https://api.github.com/repos/Zshwork-hub/multi-site-auto-checkin/releases/latest"
LOG = logging.getLogger(__name__)


def release_number(tag):
    if isinstance(tag, str) and re.fullmatch(r"checkin-v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", tag):
        return tuple(map(int, tag[9:].split(".")))
    raise ValueError("版本号不符合正式发布格式")


release_number(VERSION)


class Maintenance:
    def __init__(self, store):
        self.store = store
        self.vault = BackupVault(store)
        self.lock = Lock()
        self.check_lock = Lock()
        self.writers = 0
        self.recovering = False
        self.busy = False
        self.last_check = None
        self.status = "unchecked"
        self.latest = None
        # 记录版本在此数据库首次启动的时间，容器重启不会改写时间。
        with store._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS installed_release (
                id INTEGER PRIMARY KEY, version TEXT NOT NULL, installed_at INTEGER NOT NULL)""")
            db.execute("""INSERT INTO installed_release VALUES(1,?,?)
                          ON CONFLICT(id) DO UPDATE SET version=excluded.version,installed_at=excluded.installed_at
                          WHERE version<>excluded.version""", (VERSION, int(time.time())))
            self.installed = db.execute("SELECT installed_at FROM installed_release WHERE id=1").fetchone()[0]

    @contextmanager
    def recovery_window(self):
        with self.lock:
            if self.busy or self.recovering or self.writers != 1:
                raise RecoveryError("有其他操作正在进行，请稍后恢复")
            self.recovering = True
        try:
            yield
        finally:
            with self.lock:
                self.recovering = False

    def version(self):
        return dict(current=VERSION, installed_at=self.installed, checked_at=self.last_check,
                    status=self.status, latest=self.latest)

    def check_release(self):
        if not self.check_lock.acquire(blocking=False):
            raise RecoveryError("正在检查更新，请稍后刷新")
        try:
            if self.last_check and time.time() - self.last_check < 60:
                return self.version()
            try:
                response = requests.get(RELEASE_API, headers={"Accept": "application/vnd.github+json"},
                                        timeout=(4, 7), allow_redirects=False)
                if response.status_code != 200:
                    raise ValueError("无法读取发布信息")
                data = response.json()
                if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
                    raise ValueError("没有可用正式版")
                current = release_number(VERSION)
                latest = release_number(data.get("tag_name"))
                self.latest = data["tag_name"]
                self.status = "available" if latest > current else "current" if latest == current else "ahead"
            except (requests.RequestException, ValueError):
                self.status = "unavailable"
                self.latest = None
            self.last_check = int(time.time())
            return self.version()
        finally:
            self.check_lock.release()

    def status_info(self):
        try:
            copies = self.vault.inventory()
        except (sqlite3.Error, OSError, RecoveryError):
            return dict(version=self.version(), backups=[], busy=self.busy, error="暂时无法读取备份列表")
        return dict(version=self.version(), backups=copies, busy=self.busy, error=self.vault.last_error)

    def backup(self, actor=None):
        with self.lock:
            if self.busy or self.recovering:
                raise RecoveryError("备份或恢复正在进行")
            self.busy = True
        try:
            sid = self.vault.take("manual" if actor else "daily", actor=actor)
            self.vault.last_error = None
            return sid
        except (OSError, sqlite3.Error) as exc:
            self.vault.last_error = "无法创建备份，请检查磁盘空间与目录权限"
            raise RecoveryError(self.vault.last_error) from exc
        except RecoveryError as exc:
            if not actor:
                self.vault.last_error = str(exc)
            raise
        finally:
            with self.lock:
                self.busy = False

    async def auto_backup(self):
        while True:
            try:
                await asyncio.to_thread(self.backup)
            except RecoveryError:
                LOG.warning("自动备份未完成，下次检查时重试")
            except Exception as exc:
                self.vault.last_error = "自动备份失败，稍后重试"
                LOG.warning("备份服务异常 %s", type(exc).__name__)
            # 进程启动先检查一次。跨过北京时间零点后 15 分钟内再次检查。
            await asyncio.sleep(900)
