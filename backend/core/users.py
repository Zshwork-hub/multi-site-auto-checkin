"""平台用户、密码重置和登录会话。"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, asdict
from threading import BoundedSemaphore
from uuid import uuid4

from .storage import SQLitePlatformStore
from . import delivery, protection as guard


RESET_TTL = 86400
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


def _username(value: str) -> str:
    """只在创建或改名时校验。登录继续匹配数据库中的历史用户名。"""
    name = value.strip()
    if not 3 <= len(name) <= 16:
        raise ValueError("用户名须为 3～16 个字符")
    if not name[0].isalpha():
        raise ValueError("用户名请以字母或汉字开头")
    if any(not (c.isalpha() or c.isdecimal() or c in "._-") for c in name):
        raise ValueError("用户名只能用字母、汉字、数字和 . _ -")
    if name[-1] in "._-" or re.search(r"[._-]{2}", name):
        raise ValueError("用户名中的 . _ - 不能连用或放在末尾")
    return name


def _comparable(value: str) -> str:
    # 仅用于判断明显弱口令。保存及登录时始终使用原文，包括大小写和空格。
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _validate_password(password: str, username: str) -> None:
    if not 15 <= len(password) <= 64:
        raise ValueError("新密码须为 15～64 个字符")
    if any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in password):
        raise ValueError("密码中不能包含换行或控制字符")
    value = _comparable(password)
    if value == _comparable(username):
        raise ValueError("密码不能与用户名相同")
    if not value or all(c.isspace() or unicodedata.category(c) == "Cf" for c in value):
        raise ValueError("密码不能全是空白或不可见字符")
    # 只在本站判断完整密码，不向外部服务发送输入内容。
    sequences = ("0123456789", "abcdefghijklmnopqrstuvwxyz", "qwertyuiopasdfghjklzxcvbnm")
    if len(value) == 1 or value in (value + value)[1:-1] or any(
        value in seq * 8 or value in seq[::-1] * 8 for seq in sequences
    ):
        raise ValueError("请避开重复或连续的字符，可用几个无关的词组成长密码")
    if re.fullmatch(r"(?:password|passw0rd|qwerty|admin|administrator|letmein|iloveyou|checkin)[\W\d_]*", value):
        raise ValueError("这个密码太常见，请换一个更难猜的长密码")


class LoginThrottled(guard.Limited):
    def __init__(self, seconds: int):
        self.seconds = max(1, seconds)
        super().__init__(f"登录尝试过于频繁，请在 {self.seconds} 秒后重试")


def _login_key(db, name: str) -> str:
    return guard.fingerprint(db, "login:" + name.strip().casefold())


def _clear_login_attempts(db, *names: str) -> None:
    db.executemany("DELETE FROM auth_attempts WHERE source=?", [(_login_key(db, name),) for name in names])


def _reserve_attempt(db, key: str, limit: int) -> tuple[bool, int]:
    """固定一分钟窗口。提前占位防止并发绕开限制，拒绝后不延长等待。"""
    now = int(time.time())
    db.execute("DELETE FROM auth_attempts WHERE expires_at<=?", (now,))
    reserved = db.execute("""
        INSERT INTO auth_attempts VALUES (?,1,?)
        ON CONFLICT(source) DO UPDATE SET hits=hits+1 WHERE hits<?
    """, (key, now + 60, limit)).rowcount
    until = db.execute("SELECT expires_at FROM auth_attempts WHERE source=?", (key,)).fetchone()[0]
    return bool(reserved), until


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
            db.execute("UPDATE activity_rosters SET owner_id = ? WHERE owner_id = ''", (user.id,))
        return user

    @staticmethod
    def _new_user(username: str, password: str, role: str) -> tuple[User, bytes, bytes]:
        user = User(uuid4().hex, _username(username), role)
        _validate_password(password, user.username)
        salt = secrets.token_bytes(16)
        return user, salt, _password_hash(password, salt)

    @staticmethod
    def _insert_user(db: sqlite3.Connection, user: User, salt: bytes, password_hash: bytes) -> None:
        db.execute("INSERT INTO platform_users (id, username, username_key, role, salt, password_hash, registered_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (user.id, user.username, user.username.casefold(), user.role, salt, password_hash, int(time.time())))
        _clear_login_attempts(db, user.username)

    def signup(self, username, password, source):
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
        name = username.strip()
        if not re.fullmatch(r"[\w.-]{3,40}", name) or not 1 <= len(password) <= 128:
            return None
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            key = _login_key(db, name)
            reserved, until = _reserve_attempt(db, key, 5)
            if not reserved:
                raise LoginThrottled(until - int(time.time()))
            row = db.execute("SELECT * FROM platform_users WHERE username_key = ?", (name.casefold(),)).fetchone()
        # 未注册、停用和已注册的用户名使用相同的限制和失败提示。
        salt = bytes(16) if row is None else row["salt"]
        try:
            actual = _password_hash(password, salt)
        except AuthenticationBusy:
            # 计算资源繁忙没有验证密码，不应算作用户输错。
            with self.store._connection() as db:
                db.execute("UPDATE auth_attempts SET hits=hits-1 WHERE source=? AND expires_at=? AND hits>0",
                           (key, until))
            raise
        if row is None or not row["enabled"] or not hmac.compare_digest(actual, row["password_hash"]):
            return None
        user = User(row["id"], row["username"], row["role"])
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT password_hash FROM platform_users WHERE id = ? AND enabled = 1",
                               (user.id,)).fetchone()
            if saved is None or not hmac.compare_digest(saved["password_hash"], actual):
                return None
            _clear_login_attempts(db, user.username)
            token = self._new_session(db, user.id)
        return user, token

    def update_profile(self, user: User, current: str, username: str | None, password: str | None) -> None:
        name = user.username if username is None else username.strip()
        if name != user.username:
            name = _username(name)
        if password is not None:
            _validate_password(password, name)
        elif name == user.username:
            raise ValueError("请修改用户名或填写新密码")
        with self.store._connection() as db:
            row = db.execute("SELECT salt,password_hash FROM platform_users WHERE id=? AND enabled=1",
                             (user.id,)).fetchone()
        if not row or not hmac.compare_digest(_password_hash(current, row["salt"]), row["password_hash"]):
            raise ValueError("当前密码不正确")
        if password == current:
            raise ValueError("新密码不能与当前密码相同")
        if password is None and _comparable(name) == _comparable(current):
            raise ValueError("新用户名不能与当前密码相同")
        # 改名也轮换盐，避免并发登录在撤销会话后仍能使用旧用户名完成登录。
        salt = secrets.token_bytes(16)
        digest = _password_hash(password if password is not None else current, salt)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM platform_users WHERE username_key=? AND id<>?",
                          (name.casefold(), user.id)).fetchone():
                raise ValueError("用户名已被使用")
            changed = db.execute(
                "UPDATE platform_users SET username=?,username_key=?,salt=?,password_hash=? "
                "WHERE id=? AND username=? AND password_hash=? AND enabled=1",
                (name, name.casefold(), salt, digest, user.id, user.username, row["password_hash"]))
            if not changed.rowcount:
                raise ValueError("账号状态已变化，请重新登录")
            db.execute("DELETE FROM platform_sessions WHERE user_id=?", (user.id,))
            db.execute("DELETE FROM password_resets WHERE user_id=?", (user.id,))
            _clear_login_attempts(db, user.username, name)

    def allow_auth_attempt(self, source: str) -> bool:
        with self.store._connection() as db:
            key = guard.fingerprint(db, "source:" + source)
            return _reserve_attempt(db, key, 30)[0]

    def create_reset(self, user_id: str, *, actor=None) -> str:
        code = secrets.token_urlsafe(24)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM platform_users WHERE id = ? AND role = 'user'", (user_id,)).fetchone():
                raise KeyError(user_id)
            if actor:
                delivery.audit(db, actor, "生成密码重置链接", user_id[:8])
            db.execute("INSERT INTO password_resets VALUES (?, ?, ?) ON CONFLICT(user_id) "
                       "DO UPDATE SET token_hash=excluded.token_hash, expires_at=excluded.expires_at",
                       (user_id, _digest(code), int(time.time()) + RESET_TTL))
        return code

    def reset_password(self, code: str, password: str) -> None:
        token_hash = _digest(code.strip())
        with self.store._connection() as db:
            owner = db.execute("""
                SELECT u.id,u.username FROM password_resets r JOIN platform_users u ON u.id=r.user_id
                WHERE r.token_hash=? AND r.expires_at>?
            """, (token_hash, int(time.time()))).fetchone()
        if owner is None:
            raise ValueError("重置链接已失效，请联系管理员")
        _validate_password(password, owner["username"])
        salt = secrets.token_bytes(16)
        password_hash = _password_hash(password, salt)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT user_id FROM password_resets WHERE token_hash = ? AND expires_at > ?",
                             (token_hash, int(time.time()))).fetchone()
            if row is None or row["user_id"] != owner["id"]:
                raise ValueError("重置链接已失效，请联系管理员")
            user_id = row["user_id"]
            _clear_login_attempts(db, owner["username"])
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
                    AND (instr(lower(b.name), ?) > 0 OR instr(lower(b.module_id), ?) > 0
                    OR EXISTS (SELECT 1 FROM accounts a WHERE a.credential_id=b.id AND a.status='active'
                        AND (instr(lower(a.name), ?) > 0 OR instr(a.external_uid, ?) > 0))))
                GROUP BY u.id ORDER BY u.username_key
            """, (query, query, query, query, query, query)).fetchall()
        return [dict(row) for row in rows]

    def all_users(self) -> list[User]:
        with self.store._connection() as db:
            rows = db.execute("SELECT id, username, role FROM platform_users WHERE enabled = 1 ORDER BY id").fetchall()
        return [User(**dict(row)) for row in rows]

    def is_enabled(self, user_id: str) -> bool:
        with self.store._connection() as db:
            return db.execute("SELECT 1 FROM platform_users WHERE id = ? AND enabled = 1", (user_id,)).fetchone() is not None

    def set_enabled(self, user_id: str, enabled: bool, *, actor=None) -> None:
        with self.store._connection() as db:
            updated = db.execute("UPDATE platform_users SET enabled = ? WHERE id = ? AND role = 'user'",
                                 (enabled, user_id)).rowcount
            if not updated:
                raise KeyError(user_id)
            if actor:
                delivery.baseline(db, "owner", user_id)
                delivery.audit(db, actor, "恢复访问" if enabled else "暂停访问", user_id[:8])
            if not enabled:
                db.execute("DELETE FROM platform_sessions WHERE user_id = ?", (user_id,))

    def verify_current(self, user: User, password: str) -> bytes:
        """在进入写事务前验证一次管理员或普通用户的当前密码。"""
        with self.store._connection() as db:
            row = db.execute("SELECT salt,password_hash FROM platform_users WHERE id=? AND enabled=1",
                             (user.id,)).fetchone()
        if not row or not hmac.compare_digest(_password_hash(password, row["salt"]), row["password_hash"]):
            raise PermissionError("当前密码不正确")
        return row["password_hash"]

    @staticmethod
    def verify_session_in(db, user_id, digest, token):
        # 密码验证后可能已退出、改密或被停用。操作必须仍属于刚才验证的会话。
        active = db.execute("""
            SELECT 1 FROM platform_sessions s JOIN platform_users u ON u.id=s.user_id
            WHERE s.user_id=? AND s.token_hash=? AND s.expires_at>? AND u.enabled=1 AND u.password_hash=?
        """, (user_id, _digest(token), int(time.time()), digest)).fetchone()
        if not active:
            raise PermissionError("账号状态已变化，请重新登录")

    def delete_user(self, user_id: str, *, actor: str, username: str, binding_count: int) -> None:
        self._remove(user_id, username, binding_count, actor=actor)

    def erase_self(self, user, username, binding_count, digest, token):
        if user.role != "user":
            raise PermissionError("管理员不能自助注销")
        self._remove(user.id, username, binding_count, verified=(digest, token))

    def _remove(self, user_id, username, binding_count, *, actor=None, verified=None):
        from .recovery import remember_erasure
        with self.store.archive_lock, self.store._connection() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            if verified is not None:
                self.verify_session_in(db, user_id, *verified)
            elif actor == user_id or not db.execute(
                "SELECT 1 FROM platform_users WHERE id=? AND role='admin' AND enabled=1", (actor,)
            ).fetchone():
                raise PermissionError("只能由管理员删除普通用户")
            target = db.execute("SELECT username,role FROM platform_users WHERE id=?", (user_id,)).fetchone()
            if not target:
                raise KeyError(user_id)
            if target["role"] != "user":
                raise PermissionError("不能删除管理员账号")
            count = db.execute("SELECT COUNT(*) FROM credentials WHERE owner_id=?", (user_id,)).fetchone()[0]
            if username != target["username"] or binding_count != count:
                raise ValueError("用户名或绑定数量已变化，请刷新用户详情后重新确认")
            if db.execute("""
                SELECT 1 FROM runs WHERE owner_id=? AND status='running'
                UNION ALL SELECT 1 FROM scheduled_runs WHERE user_id=? AND status='running'
                UNION ALL SELECT 1 FROM delivery_queue WHERE user_id=? AND state='sending' AND available>?
                LIMIT 1
            """, (user_id, user_id, user_id, int(time.time()))).fetchone():
                raise ValueError("该用户有任务或通知正在处理，请稍后再删除")
            _clear_login_attempts(db, target["username"])
            remember_erasure(db, self.store.database_path, user_id)
            erase_user_rows(db, user_id)
            if verified is not None:
                delivery.audit(db, "", "用户自行注销")
            else:
                delivery.audit(db, actor, "删除平台用户", user_id[:8])


def erase_user_rows(db, user_id):
    # 先按绑定 ID 清理调度起点，再让外键级联移除角色和运行明细。
    db.execute("""
        DELETE FROM plan_baselines
        WHERE (scope='owner' AND subject=?)
           OR (scope IN ('permission','personal') AND instr(subject, ? || ':')=1)
           OR (scope='binding' AND subject IN (SELECT id FROM credentials WHERE owner_id=?))
    """, (user_id, user_id, user_id))
    for table in ("platform_sessions", "password_resets", "personal_tasks", "personal_notifications",
                  "notification_tests", "delivery_queue", "scheduled_runs", "onboarding"):
        db.execute(f"DELETE FROM {table} WHERE user_id=?", (user_id,))
    # 清掉用户与绑定维度的操作间隔，保留平台/网络级反滥用计数。
    db.execute("""
        DELETE FROM guard_counts WHERE key IN ('batch:'||:id,'qr:'||:id,'binding:'||:id,
            'sync-user:'||:id,'sender:'||:id,'push:'||:id)
            OR instr(key,'sync:'||:id||':')=1
            OR (key LIKE 'manual:%' AND EXISTS (
                SELECT 1 FROM credentials c WHERE c.owner_id=:id AND instr(key,'manual:'||c.id||':')=1))
    """, {"id": user_id})
    db.execute("DELETE FROM module_access WHERE owner=?", (user_id,))
    db.execute("DELETE FROM activity_rosters WHERE owner_id=?", (user_id,))
    db.execute("DELETE FROM runs WHERE owner_id=?", (user_id,))
    db.execute("DELETE FROM credentials WHERE owner_id=?", (user_id,))
    db.execute("DELETE FROM platform_users WHERE id=?", (user_id,))
