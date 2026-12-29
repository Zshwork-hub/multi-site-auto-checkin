"""本机加密恢复库。只接受本服务创建且能用当前主密钥验证的快照。"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken

from . import delivery, protection
from .storage import BEIJING, run_history_start

LIMIT = 64 * 1024 * 1024
KEEP = {"daily": 7, "manual": 3, "safety": 2}
MARKER = b"checkin-archive-v1"


class RecoveryError(Exception):
    """只向界面返回不含路径、密钥或数据库内容的操作说明。"""


def archive_path(database):
    return Path(str(database) + ".recovery.sqlite3")


def remember_erasure(db, database, user_id):
    """与删除同一事务登记不可逆标记，整库还原时排除已经注销或被移除的用户。"""
    path = archive_path(database)
    if not path.exists():
        return
    if path.is_symlink():
        raise RecoveryError("恢复库位置异常，暂时不能注销，请联系管理员")
    try:
        db.execute("ATTACH DATABASE ? AS vault", (str(path),))
        db.execute("INSERT OR REPLACE INTO vault.erased VALUES(?,?)",
                   (_label(user_id), int(time.time())))
    except sqlite3.Error:
        raise RecoveryError("暂时不能登记删除，请联系管理员检查备份状态") from None


def _expired(now):
    return run_history_start(now).timestamp()


def _check(db):
    if (db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise RecoveryError("数据库完整性检查失败")


def _validate(db, cipher):
    _check(db)
    if not db.execute("SELECT 1 FROM platform_users WHERE role='admin' AND enabled=1").fetchone():
        raise RecoveryError("快照中没有可用管理员")
    try:
        for row in db.execute("SELECT encrypted_value FROM credentials UNION ALL "
                              "SELECT token FROM personal_notifications WHERE token IS NOT NULL"):
            cipher.decrypt(row[0])
    except InvalidToken:
        raise RecoveryError("主密钥与快照内的凭据不匹配") from None


def _open(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _prune(db, now):
    db.execute("DELETE FROM snapshots WHERE created<?", (_expired(now),))
    for kind, count in KEEP.items():
        db.execute("DELETE FROM snapshots WHERE kind=? AND seq NOT IN "
                   "(SELECT seq FROM snapshots WHERE kind=? ORDER BY seq DESC LIMIT ?)", (kind, kind, count))
    db.execute("DELETE FROM erased WHERE removed < COALESCE((SELECT MIN(created) FROM snapshots),?)",
               (int(now.timestamp()),))


@contextmanager
def _catalog(file, cipher):
    if file.is_symlink():
        raise RecoveryError("恢复库位置异常")
    if not file.exists():
        os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(file)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS snapshots (
                seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
                created INTEGER NOT NULL, day TEXT NOT NULL, size INTEGER NOT NULL, payload BLOB NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_daily ON snapshots(day) WHERE kind='daily';
            CREATE TABLE IF NOT EXISTS erased (fingerprint BLOB PRIMARY KEY, removed INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS archive_identity (id INTEGER PRIMARY KEY, proof BLOB NOT NULL);
        """)
        # 首次启动若密钥配置有误，不能把一个空恢复库永久绑定到错误密钥。
        # 已有备份必须通过身份校验，再执行任何清理或写入。
        if db.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone():
            proof = db.execute("SELECT proof FROM archive_identity WHERE id=1").fetchone()
            try:
                if not proof or cipher.decrypt(proof[0]) != MARKER:
                    raise InvalidToken
            except InvalidToken:
                raise RecoveryError("主密钥与已有恢复库不一致") from None
        yield db


def _prefix(row):
    return MARKER + f"|{row['id']}|{row['kind']}|{row['created']}|".encode()


def _read(db, sid, cipher, now):
    row = db.execute("SELECT * FROM snapshots WHERE id=? AND created>=? AND length(payload)<?",
                     (sid, _expired(now), LIMIT * 2)).fetchone()
    if not row:
        raise RecoveryError("备份已过期或不存在，请刷新列表")
    try:
        content = cipher.decrypt(row["payload"])
    except InvalidToken:
        raise RecoveryError("备份已损坏或主密钥不匹配") from None
    prefix = _prefix(row)
    if not content.startswith(prefix) or len(content) != len(prefix) + row["size"]:
        raise RecoveryError("备份与清单不一致")
    return content[len(prefix):]


def _today(now=None):
    return (now or datetime.now(BEIJING)).astimezone(BEIJING)


def _label(user_id):
    return hashlib.sha256(user_id.encode()).digest()


@contextmanager
def verified_copy(file, cipher, sid, now):
    if not file.is_file() or file.is_symlink():
        raise RecoveryError("未找到恢复库")
    with TemporaryDirectory() as work:
        path = Path(work) / "verified.db"
        with closing(_open(file)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            payload = _read(db, sid, cipher, now)
            removed = {row[0] for row in db.execute("SELECT fingerprint FROM erased")}
        path.write_bytes(payload)
        del payload
        with closing(sqlite3.connect(path)) as saved, saved:
            from .users import erase_user_rows
            saved.execute("PRAGMA foreign_keys=ON")
            saved.execute("PRAGMA secure_delete=ON")
            saved.execute("PRAGMA trusted_schema=OFF")
            for uid, in saved.execute("SELECT id FROM platform_users WHERE role='user'").fetchall():
                if _label(uid) in removed:
                    erase_user_rows(saved, uid)
            _validate(saved, cipher)
        yield path


class BackupVault:
    def __init__(self, store):
        self.store = store
        self.file = archive_path(store.database_path)
        self.cipher = store._cipher
        self.last_error = None

    def inventory(self):
        if self.file.is_symlink():
            raise RecoveryError("恢复库位置异常")
        if not self.file.is_file():
            return []
        with closing(_open(self.file)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT id,kind,created,size FROM snapshots WHERE created>=? ORDER BY seq DESC LIMIT 12",
                (_expired(_today()),))]

    def take(self, kind="daily", now=None, *, actor=None):
        if kind not in KEEP:
            raise ValueError("未知备份类型")
        now = _today(now)
        date = now.date().isoformat()
        with self.store.archive_lock, _catalog(self.file, self.cipher) as db:
            _prune(db, now)
            if kind == "daily" and db.execute(
                    "SELECT 1 FROM snapshots WHERE kind='daily' AND day=?", (date,)).fetchone():
                return None
            if kind == "manual" and db.execute(
                    "SELECT 1 FROM snapshots WHERE kind='manual' AND created>?",
                    (now.timestamp() - 60,)).fetchone():
                raise RecoveryError("刚刚已备份，请一分钟后再试")
            db.commit()
            source = self.store.database_path
            if source.stat().st_size > LIMIT:
                raise RecoveryError("数据库超过 64 MB，请通过服务器维护命令备份")
            if shutil.disk_usage(source.parent).free < max(source.stat().st_size * 4, 32 * 1024**2):
                raise RecoveryError("磁盘空余空间不足")
            with TemporaryDirectory() as work:
                path = Path(work) / "snapshot.db"
                with closing(_open(source)) as src, closing(sqlite3.connect(path)) as dest:
                    src.backup(dest)
                    dest.execute("PRAGMA secure_delete=ON")
                    for table in ("platform_sessions", "password_resets", "auth_attempts"):
                        dest.execute(f"DELETE FROM {table}")
                    dest.commit()
                    dest.execute("VACUUM")
                    _validate(dest, self.cipher)
                size = path.stat().st_size
                if size > LIMIT:
                    raise RecoveryError("快照超过 64 MB，请通过服务器维护命令备份")
                row = dict(id=uuid4().hex, kind=kind, created=int(now.timestamp()), day=date, size=size)
                token = self.cipher.encrypt(_prefix(row) + path.read_bytes())
            db.execute("INSERT OR REPLACE INTO archive_identity VALUES(1,?)", (self.cipher.encrypt(MARKER),))
            db.execute("INSERT INTO snapshots(id,kind,created,day,size,payload) VALUES(:id,:kind,:created,:day,:size,:payload)",
                       dict(row, payload=token))
            del token
            _read(db, row["id"], self.cipher, now)
            _prune(db, now)
        if actor:
            with self.store._connection() as live:
                delivery.audit(live, actor, "手动备份" if kind == "manual" else "恢复前备份")
        return row["id"]

    def verify(self, sid):
        with self.store.archive_lock, verified_copy(self.file, self.cipher, sid, _today()) as saved:
            with closing(_open(saved)) as db:
                return {key: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        for key, table in (("users", "platform_users"), ("bindings", "credentials"),
                                           ("runs", "runs"))}

    def restore_settings(self, sid, admin, digest, token):
        """在线只还原全局定时、配额、限流和缺失历史。不覆盖身份、访问权或个人绑定。"""
        from .users import UserStore
        now = _today()
        with self.store.archive_lock, verified_copy(self.file, self.cipher, sid, now) as saved:
            with self.store._connection() as db:
                if not protection.config(db).maintenance:
                    raise RecoveryError("请先在平台设置中开启维护模式")
                UserStore.verify_session_in(db, admin.id, digest, token)
            self.take("safety", actor=admin.id)
            with self.store._connection() as db:
                db.execute("ATTACH DATABASE ? AS old", (str(saved),))
                db.execute("BEGIN IMMEDIATE")
                UserStore.verify_session_in(db, admin.id, digest, token)
                current = protection.config(db)
                if not current.maintenance or not db.execute("""
                        SELECT 1 FROM main.platform_users u JOIN old.platform_users o USING(id)
                        WHERE u.id=? AND u.role='admin' AND o.role='admin'
                        """, (admin.id,)).fetchone():
                    raise RecoveryError("管理员或维护状态已变化")
                stored = db.execute("SELECT value FROM old.guard_config WHERE key='policy'").fetchone()
                policy = protection.Policy.model_validate_json(stored[0]) if stored else protection.Policy()
                protection.save(db, policy.model_copy(update={"maintenance": True, "registration": current.registration}))
                db.execute("DELETE FROM main.guard_config WHERE key LIKE 'quota:%'")
                for key, value in db.execute("SELECT key,value FROM old.guard_config WHERE key LIKE 'quota:%'"):
                    protection.save(db, protection.Quota.model_validate_json(value), key[6:])
                # 在同一个事务内重建时间表，并防止旧时间触发额外补跑。
                tasks = {row[0] for row in db.execute(
                    "SELECT task_id FROM main.task_schedules UNION SELECT task_id FROM old.task_schedules")}
                db.execute("DELETE FROM main.task_schedules")
                db.execute("INSERT INTO main.task_schedules(task_id,time,enabled) "
                           "SELECT task_id,time,enabled FROM old.task_schedules")
                for task in tasks:
                    delivery.baseline(db, "task", task)
                restored = _fill_gaps(db, now)
                _check(db)
                delivery.audit(db, admin.id, "恢复配置与记录", f"补回 {restored} 条")
                return restored


def _fill_gaps(db, now):
    # 外键及用户归属在写入时再检查，备份里的会话、重置链接和待发送消息均不导入。
    cutoff = run_history_start(now)
    db.execute("""
        CREATE TEMP TABLE missing AS
        SELECT r.id FROM old.runs r JOIN main.platform_users u ON u.id=r.owner_id
        WHERE r.started_at>=? AND r.status!='running' AND NOT EXISTS (
            SELECT 1 FROM main.runs n WHERE n.id=r.id)
    """, (cutoff.astimezone(timezone.utc).isoformat(),))
    count = db.execute("SELECT COUNT(*) FROM missing").fetchone()[0]
    columns = "id,owner_id,task_id,account_id,status,started_at,finished_at,summary,credential_id,credential_name,batch_id"
    db.execute(f"INSERT INTO main.runs({columns}) SELECT {columns} FROM old.runs WHERE id IN (SELECT id FROM missing)")
    db.execute("""INSERT INTO main.run_items(run_id,status,game,role_uid,reward,message)
                  SELECT run_id,status,game,role_uid,reward,message FROM old.run_items
                  WHERE run_id IN (SELECT id FROM missing)""")
    first = cutoff.date().isoformat()
    db.execute("""INSERT OR IGNORE INTO main.activity_rosters(owner_id,module_id,day,targets)
                  SELECT owner_id,module_id,day,targets FROM old.activity_rosters
                  WHERE day>=? AND owner_id IN (SELECT id FROM main.platform_users)""", (first,))
    # 恢复计划时以当前投递队列为准，不能创建不存在的“待提交”或“重试中”提示。
    db.execute("""
        INSERT OR IGNORE INTO main.scheduled_runs
            (user_id,task_id,day,planned_at,started_at,status,interrupted_at,notification_status)
        SELECT s.user_id,s.task_id,s.day,s.planned_at,s.started_at,s.status,s.interrupted_at,
            CASE WHEN live.state='retry' THEN 'failed'
                 WHEN live.state IS NOT NULL THEN live.state
                 WHEN saved.state IN ('pending','retry','sending') THEN 'cancelled'
                 ELSE s.notification_status END
        FROM old.scheduled_runs s
        LEFT JOIN main.delivery_queue live USING (user_id,task_id,day)
        LEFT JOIN old.delivery_queue saved USING (user_id,task_id,day)
        WHERE s.day>=? AND s.status!='running' AND s.user_id IN (SELECT id FROM main.platform_users)
    """, (first,))
    return count


def recover_new(file: Path, destination: Path, key: bytes, sid: str):
    """灾难恢复只创建新库，已有文件绝不覆盖。恢复后由站长复核并手动解除维护。"""
    from .storage import SQLitePlatformStore
    now = _today()
    with verified_copy(file, Fernet(key), sid, now) as saved:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with closing(_open(saved)) as src, closing(sqlite3.connect(destination)) as db:
                src.backup(db)
            restored = SQLitePlatformStore(destination, key)
            with restored._connection() as db:
                for table in ("platform_sessions", "password_resets", "auth_attempts"):
                    db.execute(f"DELETE FROM {table}")
                db.execute("""UPDATE scheduled_runs SET notification_status='cancelled'
                           WHERE (user_id,task_id,day) IN (
                             SELECT user_id,task_id,day FROM delivery_queue
                             WHERE state IN ('pending','retry','sending')
                           )""")
                db.execute("UPDATE delivery_queue SET state='cancelled',lease=NULL "
                           "WHERE state IN ('pending','retry','sending')")
                db.execute("UPDATE runs SET status='interrupted',summary='从备份恢复，原任务结果待核对',"
                           "finished_at=? WHERE status='running'", (now.astimezone(timezone.utc).isoformat(),))
                db.execute("UPDATE scheduled_runs SET status='interrupted',interrupted_at=? WHERE status='running'",
                           (now.isoformat(),))
                protection.save(db, protection.config(db).model_copy(update={"maintenance": True}))
                for uid, in db.execute("SELECT id FROM platform_users"):
                    delivery.baseline(db, "owner", uid)
                _check(db)
            restored.prune_runs(now)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
