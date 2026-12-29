"""SQLite 运行记录和加密凭据存储。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from copy import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet

from .models import AccountProfile, RunRecord, TaskItemResult


BEIJING = ZoneInfo("Asia/Shanghai")
RUN_HISTORY_DAYS = 7


def run_history_start(now: datetime) -> datetime:
    today = now.astimezone(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=RUN_HISTORY_DAYS - 1)


def remember_roster(db, owner, module, *, started=False):
    """每个模块每天只保留一份内部 ID 清单。同一天的绑定变化不会倒改往日。"""
    day = datetime.now(BEIJING).date().isoformat()
    key = (owner, module, day)
    exists = db.execute(
        "SELECT 1 FROM activity_rosters WHERE owner_id=? AND module_id=? AND day=?", key
    ).fetchone()
    if (started and exists) or (not started and not exists):
        return
    scope = {}
    for binding, role in db.execute("""
        SELECT c.id, a.id FROM credentials c
        LEFT JOIN accounts a ON a.credential_id=c.id AND a.status='active'
        WHERE c.owner_id=? AND c.module_id=? AND c.status='active'
    """, (owner, module)):
        scope.setdefault(binding, [])
        if role:
            scope[binding].append(role)
    db.execute("INSERT OR REPLACE INTO activity_rosters VALUES(?,?,?,?)", (*key, json.dumps(scope)))


class CredentialChanged(ValueError):
    """角色查询期间凭据已被更新。"""


class SQLitePlatformStore:
    """保存账号元数据、凭据密文和任务运行记录。

    ``master_key`` 应来自部署环境变量或密钥管理服务，不写入数据库。
    """

    def __init__(self, database_path: str | Path, master_key: bytes):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._cipher = Fernet(master_key)
        self.archive_lock = RLock()
        self.owner_id: str | None = None
        self.enforce_limits = False
        self.last_pruned = None
        self._initialize()

    def for_user(self, user_id: str) -> SQLitePlatformStore:
        if not user_id:
            raise ValueError("缺少平台用户")
        scoped = copy(self)
        scoped.owner_id = user_id
        return scoped

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS credentials (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL DEFAULT '',
                    module_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    credential_type TEXT NOT NULL,
                    encrypted_value BLOB NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    module_id TEXT NOT NULL,
                    credential_id TEXT NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    external_uid TEXT NOT NULL,
                    identity_key TEXT NOT NULL UNIQUE,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL DEFAULT '',
                    task_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    credential_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    summary TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS activity_rosters (
                    owner_id TEXT NOT NULL, module_id TEXT NOT NULL, day TEXT NOT NULL,
                    targets TEXT NOT NULL, PRIMARY KEY (owner_id,module_id,day)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS run_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    game TEXT NOT NULL DEFAULT '',
                    role_uid TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    reward TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL
                );
                """
            )
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(accounts)")
            }
            if "identity_key" not in columns:
                self._migrate_accounts_table(connection)
            for table in ("credentials", "runs"):
                columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
                if "owner_id" not in columns:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")
            if "display_order" not in {row["name"] for row in connection.execute("PRAGMA table_info(credentials)")}:
                connection.execute("ALTER TABLE credentials ADD COLUMN display_order INTEGER")
            connection.execute("CREATE INDEX IF NOT EXISTS credentials_owner ON credentials(owner_id, module_id)")
            connection.execute("CREATE INDEX IF NOT EXISTS runs_owner ON runs(owner_id, started_at)")
            if "credential_id" not in {row["name"] for row in connection.execute("PRAGMA table_info(runs)")}:
                connection.execute("ALTER TABLE runs ADD COLUMN credential_id TEXT NOT NULL DEFAULT ''")
                connection.execute("UPDATE runs SET credential_id = COALESCE("
                                   "(SELECT credential_id FROM accounts WHERE accounts.id = runs.account_id), '')")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(runs)")}
            if "credential_name" not in columns:
                connection.execute("ALTER TABLE runs ADD COLUMN credential_name TEXT NOT NULL DEFAULT ''")
            if "batch_id" not in columns:
                connection.execute("ALTER TABLE runs ADD COLUMN batch_id TEXT NOT NULL DEFAULT ''")
            connection.execute("CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at)")
            connection.execute("CREATE INDEX IF NOT EXISTS run_items_run ON run_items(run_id)")

    def _migrate_accounts_table(self, connection: sqlite3.Connection) -> None:
        """迁移第一阶段早期版本的账号表，补充跨游戏唯一键。"""

        connection.execute("ALTER TABLE accounts RENAME TO accounts_legacy")
        connection.execute(
            """
            CREATE TABLE accounts (
                id TEXT PRIMARY KEY,
                module_id TEXT NOT NULL,
                credential_id TEXT NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                external_uid TEXT NOT NULL,
                identity_key TEXT NOT NULL UNIQUE,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL
            )
            """
        )
        rows = connection.execute("SELECT * FROM accounts_legacy").fetchall()
        for row in rows:
            metadata = json.loads(row["metadata_json"] or "{}")
            identity_key = self._account_identity(
                row["module_id"],
                row["credential_id"],
                metadata,
                row["external_uid"],
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO accounts
                    (id, module_id, credential_id, name, external_uid, identity_key,
                     metadata_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["module_id"],
                    row["credential_id"],
                    row["name"],
                    row["external_uid"],
                    identity_key,
                    row["metadata_json"],
                    row["status"],
                    row["created_at"],
                ),
            )
        connection.execute("DROP TABLE accounts_legacy")

    @staticmethod
    def _account_identity(
        module_id: str,
        credential_id: str,
        metadata: dict[str, Any],
        external_uid: str,
    ) -> str:
        return ":".join(
            (
                module_id,
                credential_id,
                str(metadata.get("game_biz") or ""),
                str(metadata.get("region") or ""),
                external_uid,
            )
        )

    def save_manual_cookie(self, module_id: str, name: str, cookie: str) -> str:
        if not cookie.strip():
            raise ValueError("Cookie 不能为空")
        return self._save_credential(module_id, name, "manual_cookie", cookie.strip())

    def save_password(self, module_id: str, name: str, email: str, password: str) -> str:
        return self._save_credential(module_id, name, "password", self._password_value(email, password))

    @staticmethod
    def _password_value(email: str, password: str) -> str:
        if not email.strip() or not password:
            raise ValueError("账号和密码必须同时填写")
        return json.dumps({"email": email.strip(), "password": password})

    def _save_credential(self, module_id: str, name: str, credential_type: str, value: str) -> str:
        credential_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        encrypted = self._cipher.encrypt(value.encode("utf-8"))
        with self._connection() as connection:
            if self.owner_id and self.enforce_limits:
                from .protection import check_binding
                connection.execute("BEGIN IMMEDIATE")
                check_binding(connection, module_id, self.owner_id)
            connection.execute(
                """
                INSERT INTO credentials
                    (id, module_id, name, credential_type, encrypted_value, created_at, owner_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (credential_id, module_id, name.strip() or "手动账号", credential_type, encrypted, now, self.owner_id or ""),
            )
            remember_roster(connection, self.owner_id or "", module_id)
        return credential_id

    def get_credential(self, credential_id: str) -> dict[str, str]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT module_id, credential_type, encrypted_value FROM credentials "
                "WHERE id = ? AND (? IS NULL OR owner_id = ?)",
                (credential_id, self.owner_id, self.owner_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"凭据不存在：{credential_id}")
        value = self._credential_value(row)
        return {"module_id": row["module_id"], **value}

    def _credential_value(self, row: sqlite3.Row) -> dict[str, str]:
        value = self._cipher.decrypt(row["encrypted_value"]).decode("utf-8")
        if row["credential_type"] == "password":
            return json.loads(value)
        return {"cookie": value}

    def replace_cookie(self, credential_id: str, module_id: str, cookie: str) -> None:
        if not cookie.strip():
            raise ValueError("Cookie 不能为空")
        self._replace_credential(credential_id, module_id, "manual_cookie", cookie.strip())

    def replace_password(self, credential_id: str, module_id: str, email: str, password: str) -> None:
        self._replace_credential(credential_id, module_id, "password", self._password_value(email, password))

    def _replace_credential(self, credential_id: str, module_id: str, credential_type: str, value: str) -> None:
        encrypted = self._cipher.encrypt(value.encode("utf-8"))
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE credentials SET encrypted_value = ? "
                "WHERE id = ? AND module_id = ? AND credential_type = ? AND status = 'active' "
                "AND (? IS NULL OR owner_id = ?)",
                (encrypted, credential_id, module_id, credential_type, self.owner_id, self.owner_id),
            )
            if cursor.rowcount != 1:
                raise KeyError("找不到可更新的账号")
            connection.execute(
                "UPDATE accounts SET status = 'inactive' WHERE credential_id = ?",
                (credential_id,),
            )

    def list_credentials(self, module_id: str | None = None, *, include_paused: bool = False,
                         created_before: str | None = None, for_display: bool = False) -> list[dict[str, Any]]:
        query = "SELECT id, module_id, name, credential_type, status FROM credentials WHERE (? IS NULL OR owner_id = ?)"
        params: tuple[Any, ...] = (self.owner_id, self.owner_id)
        if not include_paused:
            query += " AND status = 'active'"
        if module_id:
            query += " AND module_id = ?"
            params += (module_id,)
        if created_before:
            query += " AND created_at < ?"
            params += (created_before,)
        # 界面排序不改变任务调度或实际执行顺序。
        query += (" ORDER BY display_order IS NULL, display_order, created_at, id"
                  if for_display else " ORDER BY created_at, id")
        with self._connection() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            {
                "credential_id": row["id"],
                "module_id": row["module_id"],
                "name": row["name"],
                "credential_type": row["credential_type"],
                "enabled": row["status"] == "active",
            }
            for row in rows
        ]

    def reorder_credentials(self, module_id: str, expected: list[str], order: list[str]) -> None:
        """只允许重新排列当前用户在本模块的完整绑定集合（含已暂停账号）。"""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            owner = self.owner_id or ""
            current = [row[0] for row in db.execute(
                "SELECT id FROM credentials WHERE owner_id=? AND module_id=? "
                "ORDER BY display_order IS NULL,display_order,created_at,id", (owner, module_id))]
            if not current or current != expected or sorted(order) != sorted(current):
                raise ValueError("账号列表已变化，请刷新后再排序")
            db.executemany("UPDATE credentials SET display_order=? WHERE id=? AND owner_id=? AND module_id=?",
                           [(i, cid, owner, module_id) for i, cid in enumerate(order)])

    def remove_credential(self, credential_id: str) -> bool:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT owner_id,module_id FROM credentials WHERE id=? AND owner_id=?",
                                     (credential_id, self.owner_id or "")).fetchone()
            if row is None:
                return False
            connection.execute("DELETE FROM credentials WHERE id=?", (credential_id,))
            remember_roster(connection, row["owner_id"], row["module_id"])
            return True

    def update_binding(self, credential_id: str, name: str, enabled: bool, *,
                       expected_name: str | None = None, expected_enabled: bool | None = None) -> bool:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute("SELECT name,status,module_id FROM credentials WHERE id=? AND owner_id=?",
                                         (credential_id, self.owner_id or "")).fetchone()
            if not current:
                return False
            if ((expected_name is not None and expected_name != current["name"]) or
                    (expected_enabled is not None and expected_enabled != (current["status"] == "active"))):
                raise CredentialChanged("账号已被修改，请刷新后重试")
            if self.enforce_limits and enabled and connection.execute(
                    "SELECT 1 FROM credentials WHERE id=? AND owner_id=? AND status='paused'",
                    (credential_id, self.owner_id)).fetchone():
                from .delivery import baseline
                baseline(connection, "binding", credential_id)
            connection.execute(
                "UPDATE credentials SET name=?,status=? WHERE id=? AND owner_id=?",
                (name, "active" if enabled else "paused", credential_id, self.owner_id or ""),
            )
            remember_roster(connection, self.owner_id or "", current["module_id"])
            return True

    def upsert_accounts(
        self,
        credential_id: str,
        accounts: list[AccountProfile],
        *,
        complete: bool = True,
        expected_credential: dict[str, str] | None = None,
    ) -> list[AccountProfile]:
        """用本次查询的角色更新显示列表，保留历史角色的 ID。"""
        now = datetime.now(timezone.utc).isoformat()
        saved_accounts: dict[str, AccountProfile] = {}
        with self._connection() as connection:
            if expected_credential is not None or self.owner_id is not None:
                # 查询游戏角色期间可能另有进程更新凭据，校验和写入在同一事务内执行。
                connection.execute("BEGIN IMMEDIATE")
                credential = connection.execute(
                    "SELECT credential_type, encrypted_value FROM credentials "
                    "WHERE id = ? AND status = 'active' AND (? IS NULL OR owner_id = ?)",
                    (credential_id, self.owner_id, self.owner_id),
                ).fetchone()
                if credential is None:
                    raise CredentialChanged("登录已更新，请重新查询角色")
                if expected_credential is not None and self._credential_value(credential) != expected_credential:
                    raise CredentialChanged("登录已更新，请重新查询角色")
            if complete:
                connection.execute(
                    "UPDATE accounts SET status = 'inactive' WHERE credential_id = ? AND status = 'active'",
                    (credential_id,),
                )
            for account in accounts:
                metadata = dict(account.metadata)
                identity_key = self._account_identity(
                    account.module_id,
                    credential_id,
                    metadata,
                    account.external_uid,
                )
                connection.execute(
                    """
                    INSERT INTO accounts
                        (id, module_id, credential_id, name, external_uid, identity_key, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(identity_key) DO UPDATE SET
                        name = excluded.name,
                        metadata_json = excluded.metadata_json,
                        status = 'active'
                    """,
                    (
                        account.account_id,
                        account.module_id,
                        credential_id,
                        account.name,
                        account.external_uid,
                        identity_key,
                        json.dumps(metadata, ensure_ascii=False),
                        now,
                    ),
                )
                row = connection.execute("SELECT id FROM accounts WHERE identity_key = ?", (identity_key,)).fetchone()
                saved_accounts[row["id"]] = AccountProfile(
                    row["id"], account.module_id, account.name, account.external_uid,
                    credential_id, metadata,
                )
            scope = connection.execute("SELECT owner_id,module_id FROM credentials WHERE id=?",
                                       (credential_id,)).fetchone()
            if scope:
                remember_roster(connection, scope["owner_id"], scope["module_id"])
        return list(saved_accounts.values())

    def list_accounts(self, module_id: str | None = None) -> list[AccountProfile]:
        query = (
            "SELECT a.* FROM accounts a JOIN credentials c ON a.credential_id = c.id "
            "WHERE a.status = 'active' AND (? IS NULL OR c.owner_id = ?)"
        )
        params: tuple[Any, ...] = (self.owner_id, self.owner_id)
        if module_id:
            query += " AND a.module_id = ?"
            params += (module_id,)
        query += " ORDER BY a.created_at, a.id"
        with self._connection() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            AccountProfile(
                account_id=row["id"],
                module_id=row["module_id"],
                name=row["name"],
                external_uid=row["external_uid"],
                credential_id=row["credential_id"],
                metadata=json.loads(row["metadata_json"]),
            )
            for row in rows
        ]

    def get_account(self, account_id: str) -> AccountProfile:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT a.* FROM accounts a JOIN credentials c ON a.credential_id = c.id "
                "WHERE a.id = ? AND a.status = 'active' AND (? IS NULL OR c.owner_id = ?)",
                (account_id, self.owner_id, self.owner_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"账号不存在：{account_id}")
        return AccountProfile(
            account_id=row["id"],
            module_id=row["module_id"],
            name=row["name"],
            external_uid=row["external_uid"],
            credential_id=row["credential_id"],
            metadata=json.loads(row["metadata_json"]),
        )

    def prune_runs(self, now: datetime | None = None) -> None:
        cutoff = run_history_start(now or datetime.now(timezone.utc))
        with self._connection() as connection:
            connection.execute("DELETE FROM activity_rosters WHERE day < ?", (cutoff.date().isoformat(),))
            connection.execute("DELETE FROM runs WHERE started_at < ?",
                               (cutoff.astimezone(timezone.utc).isoformat(),))
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scheduled_runs'").fetchone():
                connection.execute("DELETE FROM scheduled_runs WHERE day < ?",
                                   (cutoff.date().isoformat(),))
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_queue'").fetchone():
                connection.execute("DELETE FROM delivery_queue WHERE day < ?", (cutoff.date().isoformat(),))
                connection.execute("DELETE FROM admin_actions WHERE created < ?", (int(cutoff.timestamp()),))
                connection.execute("DELETE FROM plan_baselines WHERE since < ?", (cutoff.astimezone(timezone.utc).isoformat(),))
                connection.execute("DELETE FROM guard_events WHERE at < ?", (int(cutoff.timestamp()),))
        self.last_pruned = now or datetime.now(timezone.utc)

    def start_run(self, task_id: str, account_id: str, *, credential_id: str | None = None,
                  batch_id: str = "") -> str:
        run_id = str(uuid.uuid4())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            owner_id = self.owner_id or ""
            credential_name = ""
            if credential_id is not None or account_id:
                row = connection.execute(
                    "SELECT id, owner_id, name, module_id FROM credentials WHERE id = COALESCE(?, "
                    "(SELECT credential_id FROM accounts WHERE id = ?)) AND (? IS NULL OR owner_id = ?)",
                    (credential_id, account_id, self.owner_id, self.owner_id),
                ).fetchone()
                if row is not None:
                    owner_id = row["owner_id"]
                    credential_id = row["id"]
                    credential_name = row["name"]
                    remember_roster(connection, owner_id, row["module_id"], started=True)
                elif self.owner_id is not None:
                    raise KeyError("找不到该账号")
            connection.execute(
                "INSERT INTO runs (id, task_id, account_id, status, started_at, owner_id, credential_id, "
                "credential_name, batch_id) VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?)",
                (run_id, task_id, account_id, datetime.now(timezone.utc).isoformat(), owner_id, credential_id or "",
                 credential_name, batch_id),
            )
        return run_id

    def finish_run(
        self,
        run_id: str,
        status: str,
        summary: str,
        items: tuple[TaskItemResult, ...] = (),
    ) -> None:
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE runs SET status = ?, summary = ?, finished_at = ? WHERE id = ? AND (? IS NULL OR owner_id = ?)",
                (status, summary, datetime.now(timezone.utc).isoformat(), run_id, self.owner_id, self.owner_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"运行记录不存在：{run_id}")
            connection.executemany(
                """
                INSERT INTO run_items (run_id, game, role_uid, status, reward, message)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (run_id, item.game, item.role_uid, item.status, item.reward, item.message)
                    for item in items
                ],
            )

    def get_run(self, run_id: str) -> RunRecord:
        with self._connection() as connection:
            row = connection.execute("SELECT r.*, COALESCE(c.name, r.credential_name) AS binding_name "
                                     "FROM runs r LEFT JOIN credentials c ON c.id = r.credential_id "
                                     "WHERE r.id = ? AND (? IS NULL OR r.owner_id = ?) AND r.started_at >= ?",
                                     (run_id, self.owner_id, self.owner_id, run_history_start(
                                         datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat())).fetchone()
        if row is None:
            raise KeyError(f"运行记录不存在：{run_id}")
        return self._run_record(row)

    @staticmethod
    def _run_record(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["id"],
            task_id=row["task_id"],
            account_id=row["account_id"],
            status=row["status"],
            started_at=datetime.fromisoformat(row["started_at"]),
            finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
            summary=row["summary"],
            credential_id=row["credential_id"],
            credential_name=row["binding_name"],
            batch_id=row["batch_id"],
        )

    def list_runs(self, limit: int = 50, *, since: str | None = None, offset: int = 0,
                  credential_id: str | None = None, task_id: str | None = None,
                  failed_only: bool = False, batch_id: str | None = None) -> list[RunRecord]:
        limit = -1 if since or batch_id else max(1, min(limit, 200))
        since = since or run_history_start(datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT r.*, COALESCE(c.name, r.credential_name) AS binding_name "
                "FROM runs r LEFT JOIN credentials c ON c.id = r.credential_id "
                "WHERE (? IS NULL OR r.owner_id = ?) AND r.started_at >= ? "
                "AND (? IS NULL OR r.credential_id = ?) AND (? IS NULL OR r.task_id = ?) "
                "AND (? IS NULL OR r.batch_id = ?) "
                "AND (NOT ? OR r.status IN ('failed', 'interrupted')) "
                "ORDER BY r.started_at DESC, r.id DESC LIMIT ? OFFSET ?",
                (self.owner_id, self.owner_id, since, credential_id, credential_id, task_id, task_id, batch_id, batch_id,
                 failed_only, limit, offset),
            ).fetchall()
        return [self._run_record(row) for row in rows]

    def get_run_items(self, run_id: str) -> list[dict[str, str]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT i.game, i.role_uid, i.status, i.reward, i.message FROM run_items i "
                "JOIN runs r ON i.run_id = r.id WHERE r.id = ? AND (? IS NULL OR r.owner_id = ?) ORDER BY i.id",
                (run_id, self.owner_id, self.owner_id),
            ).fetchall()
        return [dict(row) for row in rows]
