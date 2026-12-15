"""邀请、平台用户和登录会话保存在同一个 SQLite 数据库。"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, asdict
from threading import BoundedSemaphore
from uuid import uuid4

from .storage import SQLitePlatformStore
from . import protection as guard


INVITE_TTL = 86400
SESSION_TTL = 7 * 86400
HASH_SLOTS = BoundedSemaphore(2)


class AuthenticationBusy(RuntimeError):
    """当前正在处理其他登录请求。"""


@dataclass(frozen=True)
class User:
    id: str
    username: str
    role: str

    def public(self) -> dict[str, str]:
        return asdict(self)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _password_hash(password: str, salt: bytes) -> bytes:
    if not HASH_SLOTS.acquire(blocking=False):
        raise AuthenticationBusy
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**17, r=8, p=1, maxmem=192 * 1024**2)
    finally:
        HASH_SLOTS.release()


def _validate_password(password: str) -> None:
    if not 12 <= len(password) <= 64 or not password.strip():
        raise ValueError("密码须为 12 至 64 个字符")


def _username(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"[\w.-]{3,40}", value):
        raise ValueError("用户名须为 3 至 40 个字，可用文字、数字、下划线、点或短横线")
    return value


class UserStore:
    def __init__(self, store: SQLitePlatformStore):
        self.store = store
        with store._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS platform_users (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL, username_key TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL, salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS platform_sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES platform_users(id),
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS platform_invites (
                    id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, expires_at INTEGER NOT NULL,
                    used_by TEXT REFERENCES platform_users(id), revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS auth_attempts (
                    source TEXT PRIMARY KEY, hits INTEGER NOT NULL, expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS password_resets (
                    user_id TEXT PRIMARY KEY REFERENCES platform_users(id), token_hash TEXT NOT NULL UNIQUE,
                    expires_at INTEGER NOT NULL
                );
            """)
            guard.initialize(db)
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            if "enabled" not in {row["name"] for row in db.execute("PRAGMA table_info(platform_users)")}:
                db.execute("ALTER TABLE platform_users ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            for column in ("registered_at", "last_login"):
                if column not in {row["name"] for row in db.execute("PRAGMA table_info(platform_users)")}:
                    db.execute(f"ALTER TABLE platform_users ADD COLUMN {column} INTEGER")

    def initialized(self) -> bool:
        with self.store._connection() as db:
            return db.execute("SELECT 1 FROM platform_users LIMIT 1").fetchone() is not None

    def command_store(self, username: str | None) -> SQLitePlatformStore:
        if username is None:
            if self.initialized():
                raise ValueError("请使用 --user 指定平台用户名")
            return self.store
        with self.store._connection() as db:
            user = db.execute("SELECT id FROM platform_users WHERE username_key = ?",
                              (username.strip().casefold(),)).fetchone()
        if user is None:
            raise ValueError("找不到该平台用户")
        return self.store.for_user(user["id"])

    def create_admin(self, username: str, password: str) -> User:
        user, salt, password_hash = self._new_user(username, password, "admin")
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM platform_users LIMIT 1").fetchone():
                raise ValueError("平台管理员已初始化")
            self._insert_user(db, user, salt, password_hash)
            # 单用户数据库中的历史和绑定归首次初始化的管理员。
            db.execute("UPDATE credentials SET owner_id = ? WHERE owner_id = ''", (user.id,))
            db.execute("UPDATE runs SET owner_id = ? WHERE owner_id = ''", (user.id,))
        return user

    @staticmethod
    def _new_user(username: str, password: str, role: str) -> tuple[User, bytes, bytes]:
        _validate_password(password)
        user = User(uuid4().hex, _username(username), role)
        salt = secrets.token_bytes(16)
        return user, salt, _password_hash(password, salt)

    @staticmethod
    def _insert_user(db: sqlite3.Connection, user: User, salt: bytes, password_hash: bytes) -> None:
        db.execute("INSERT INTO platform_users (id, username, username_key, role, salt, password_hash, registered_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (user.id, user.username, user.username.casefold(), user.role, salt, password_hash, int(time.time())))

    def create_invite(self) -> dict:
        code = secrets.token_urlsafe(24)
        invite_id = uuid4().hex
        expires_at = int(time.time()) + INVITE_TTL
        with self.store._connection() as db:
            db.execute("INSERT INTO platform_invites (id, token_hash, expires_at) VALUES (?, ?, ?)",
                       (invite_id, _digest(code), expires_at))
        return {"id": invite_id, "code": code, "expires_at": expires_at}

    def list_invites(self) -> list[dict]:
        with self.store._connection() as db:
            rows = db.execute("""
                SELECT i.id, i.expires_at, u.username AS used_by,
                    CASE WHEN i.revoked THEN 'revoked' WHEN i.used_by IS NOT NULL THEN 'used'
                         WHEN i.expires_at <= ? THEN 'expired' ELSE 'pending' END AS status
                FROM platform_invites i LEFT JOIN platform_users u ON i.used_by = u.id
                ORDER BY i.expires_at DESC, i.id DESC
            """, (int(time.time()),)).fetchall()
        return [dict(row) for row in rows]

    def revoke_invite(self, invite_id: str) -> bool:
        with self.store._connection() as db:
            return db.execute("""
                UPDATE platform_invites SET revoked = 1 WHERE id = ? AND used_by IS NULL
                AND revoked = 0 AND expires_at > ?
            """, (invite_id, int(time.time()))).rowcount == 1

    def register(self, code: str, username: str, password: str) -> tuple[User, str]:
        code_hash = _digest(code.strip())
        lookup = """SELECT id FROM platform_invites WHERE token_hash = ? AND used_by IS NULL
                    AND revoked = 0 AND expires_at > ?"""
        with self.store._connection() as db:
            if db.execute(lookup, (code_hash, int(time.time()))).fetchone() is None:
                raise ValueError("邀请码无效、已使用或已过期，请联系管理员")
        user, salt, password_hash = self._new_user(username, password, "user")
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            invite = db.execute(lookup, (code_hash, int(time.time()))).fetchone()
            if invite is None:
                raise ValueError("邀请码无效、已使用或已过期，请联系管理员")
            try:
                self._insert_user(db, user, salt, password_hash)
            except sqlite3.IntegrityError:
                raise ValueError("这个用户名已被占用") from None
            db.execute("UPDATE platform_invites SET used_by = ? WHERE id = ?", (user.id, invite["id"]))
            token = self._new_session(db, user.id)
        return user, token

    def signup(self, username, password, source):
        if not re.fullmatch(r"[\w.-]{3,16}", username.strip()):
            raise ValueError("用户名须为 3 至 16 个字符，可用文字、数字、下划线、点或短横线")
        user, salt, digest = self._new_user(username, password, "user")
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            policy = guard.check_open(db)
            if not guard.hit(db, "signup:" + source, policy.per_ip):
                raise guard.Limited("当前网络今日注册名额已满")
            guard.hit(db, "registrations", policy.daily)
            try:
                self._insert_user(db, user, salt, digest)
            except sqlite3.IntegrityError:
                raise ValueError("这个用户名已被占用") from None
            return user, self._new_session(db, user.id)

    def login(self, username: str, password: str) -> tuple[User, str] | None:
        if len(password) > 128:
            return None
        with self.store._connection() as db:
            row = db.execute("SELECT * FROM platform_users WHERE username_key = ?",
                             (username.strip().casefold(),)).fetchone()
        salt = bytes(16) if row is None else row["salt"]
        actual = _password_hash(password, salt)
        if row is None or not row["enabled"] or not hmac.compare_digest(actual, row["password_hash"]):
            return None
        user = User(row["id"], row["username"], row["role"])
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT password_hash FROM platform_users WHERE id = ? AND enabled = 1",
                               (user.id,)).fetchone()
            if saved is None or not hmac.compare_digest(saved["password_hash"], actual):
                return None
            token = self._new_session(db, user.id)
        return user, token

    def allow_auth_attempt(self, source: str) -> bool:
        now = int(time.time())
        with self.store._connection() as db:
            db.execute("DELETE FROM auth_attempts WHERE expires_at <= ?", (now,))
            return db.execute("""
                INSERT INTO auth_attempts VALUES (?, 1, ?)
                ON CONFLICT(source) DO UPDATE SET hits = auth_attempts.hits + 1
                WHERE auth_attempts.hits < 30
            """, (source, now + 60)).rowcount == 1

    def create_reset(self, user_id: str) -> str:
        code = secrets.token_urlsafe(24)
        with self.store._connection() as db:
            if not db.execute("SELECT 1 FROM platform_users WHERE id = ? AND role = 'user'", (user_id,)).fetchone():
                raise KeyError(user_id)
            db.execute("INSERT INTO password_resets VALUES (?, ?, ?) ON CONFLICT(user_id) "
                       "DO UPDATE SET token_hash=excluded.token_hash, expires_at=excluded.expires_at",
                       (user_id, _digest(code), int(time.time()) + INVITE_TTL))
        return code

    def reset_password(self, code: str, password: str) -> None:
        _validate_password(password)
        token_hash = _digest(code.strip())
        salt = secrets.token_bytes(16)
        password_hash = _password_hash(password, salt)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT user_id FROM password_resets WHERE token_hash = ? AND expires_at > ?",
                             (token_hash, int(time.time()))).fetchone()
            if row is None:
                raise ValueError("重置链接已失效，请联系管理员")
            user_id = row["user_id"]
            db.execute("UPDATE platform_users SET salt = ?, password_hash = ? WHERE id = ?",
                       (salt, password_hash, user_id))
            db.execute("DELETE FROM platform_sessions WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))

    @staticmethod
    def _new_session(db: sqlite3.Connection, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute("DELETE FROM platform_sessions WHERE expires_at <= ?", (now,))
        db.execute("UPDATE platform_users SET last_login=? WHERE id=?", (now, user_id))
        db.execute("INSERT INTO platform_sessions VALUES (?, ?, ?)", (_digest(token), user_id, now + SESSION_TTL))
        return token

    def get_session(self, token: str) -> User | None:
        if not token or len(token) > 128:
            return None
        with self.store._connection() as db:
            row = db.execute("""
                SELECT u.id, u.username, u.role FROM platform_sessions s
                JOIN platform_users u ON s.user_id = u.id
                WHERE s.token_hash = ? AND s.expires_at > ? AND u.enabled = 1
            """, (_digest(token), int(time.time()))).fetchone()
        return User(**dict(row)) if row else None

    def logout(self, token: str) -> None:
        with self.store._connection() as db:
            db.execute("DELETE FROM platform_sessions WHERE token_hash = ?", (_digest(token),))

    def list_users(self, query: str) -> list[dict]:
        query = query.strip().casefold()
        with self.store._connection() as db:
            rows = db.execute("""
                SELECT u.id, u.username, u.role, u.enabled, u.registered_at, u.last_login, COUNT(c.id) AS binding_count
                FROM platform_users u LEFT JOIN credentials c ON c.owner_id = u.id
                WHERE instr(u.username_key, ?) > 0 OR instr(u.id, ?) > 0 OR EXISTS (
                    SELECT 1 FROM credentials b WHERE b.owner_id=u.id
                    AND (instr(lower(b.name), ?) > 0 OR instr(lower(b.module_id), ?) > 0))
                GROUP BY u.id ORDER BY u.username_key
            """, (query, query, query, query)).fetchall()
        return [dict(row) for row in rows]

    def all_users(self) -> list[User]:
        with self.store._connection() as db:
            rows = db.execute("SELECT id, username, role FROM platform_users WHERE enabled = 1 ORDER BY id").fetchall()
        return [User(**dict(row)) for row in rows]

    def is_enabled(self, user_id: str) -> bool:
        with self.store._connection() as db:
            return db.execute("SELECT 1 FROM platform_users WHERE id = ? AND enabled = 1", (user_id,)).fetchone() is not None

    def set_enabled(self, user_id: str, enabled: bool) -> None:
        with self.store._connection() as db:
            updated = db.execute("UPDATE platform_users SET enabled = ? WHERE id = ? AND role = 'user'",
                                 (enabled, user_id)).rowcount
            if not updated:
                raise KeyError(user_id)
            if not enabled:
                db.execute("DELETE FROM platform_sessions WHERE user_id = ?", (user_id,))
