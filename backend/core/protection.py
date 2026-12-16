"""注册与绑定配额。所有最终名额检查与写入共用一个 SQLite 写事务。"""
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field


class Limited(Exception):
    pass


class Policy(BaseModel):
    registration: bool = True
    maintenance: bool = False
    users: int = Field(50, ge=1, le=500)
    daily: int = Field(10, ge=1, le=500)
    per_ip: int = Field(3, ge=1, le=100)
    failures: int = Field(5, ge=2, le=30)
    ban_minutes: int = Field(30, ge=1, le=240)
    manual: int = Field(30, ge=10, le=3600)
    batch: int = Field(180, ge=30, le=3600)
    sync: int = Field(180, ge=30, le=3600)
    sms: int = Field(5, ge=1, le=20)
    workers: int = Field(3, ge=1, le=3)
    queue: int = Field(100, ge=1, le=100)


class Quota(BaseModel):
    people: int = Field(30, ge=1, le=500)
    total: int = Field(150, ge=1, le=2000)
    each: int = Field(10, ge=1, le=100)


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS guard_config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS guard_counts (key TEXT PRIMARY KEY, hits INTEGER, until_ts INTEGER);
        CREATE INDEX IF NOT EXISTS guard_expiry ON guard_counts(until_ts);
        CREATE TABLE IF NOT EXISTS module_access (
            module TEXT, owner TEXT, allowed INTEGER, PRIMARY KEY(module,owner));
        CREATE TABLE IF NOT EXISTS guard_events (id INTEGER PRIMARY KEY, at INTEGER, message TEXT);
    """)
    db.execute("INSERT OR IGNORE INTO guard_config VALUES('salt',?)", (secrets.token_hex(32),))


def config(db, module=None):
    key = 'quota:' + module if module else 'policy'
    cls = Quota if module else Policy
    row = db.execute("SELECT value FROM guard_config WHERE key=?", (key,)).fetchone()
    if row:
        return cls.model_validate_json(row[0])
    if module == "aivalux":
        return Quota(people=1, total=3, each=3)
    return cls()


def save(db, value, module=None):
    db.execute("INSERT OR REPLACE INTO guard_config VALUES(?,?)",
               ('quota:' + module if module else 'policy', value.model_dump_json()))


def fingerprint(db, value):
    salt = db.execute("SELECT value FROM guard_config WHERE key='salt'").fetchone()[0]
    return hmac.new(salt.encode(), value.encode(), hashlib.sha256).hexdigest()


def midnight():
    now = datetime.now(timezone(timedelta(hours=8)))
    return int((now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def count(db, key):
    row = db.execute("SELECT hits FROM guard_counts WHERE key=? AND until_ts>?", (key, int(time.time()))).fetchone()
    return row[0] if row else 0


def hit(db, key, maximum, seconds=None):
    now = int(time.time())
    end = now + seconds if seconds else midnight()
    db.execute("DELETE FROM guard_counts WHERE until_ts<=?", (now,))
    return db.execute("""INSERT INTO guard_counts VALUES(?,1,?)
        ON CONFLICT(key) DO UPDATE SET hits=hits+1 WHERE hits<?""", (key, end, maximum)).rowcount == 1


def cooldown(store, key, seconds, maximum=1):
    with store._connection() as db:
        if not hit(db, key, maximum, seconds):
            left = db.execute("SELECT until_ts FROM guard_counts WHERE key=?", (key,)).fetchone()[0]
            raise Limited(f"操作频繁，请在 {max(1, left-int(time.time()))} 秒后重试")


PAUSES = {"pause": ("资源保护", "注册、新增绑定与手动执行"),
          "registration_pause": ("注册保护", "新用户注册")}


def pause(db, reason, *, registration_only=False):
    key = "registration_pause" if registration_only else "pause"
    if not hit(db, key, 1, 1800):
        return
    label, operations = PAUSES[key]
    message = f"{label} · {reason}，暂停{operations} 30 分钟"
    event = db.execute("INSERT INTO guard_events(at,message) VALUES(?,?)", (int(time.time()), message))
    db.execute("INSERT OR REPLACE INTO guard_config VALUES(?,?)", ("event:" + key, str(event.lastrowid)))
    db.execute("DELETE FROM guard_events WHERE id <= (SELECT MAX(id)-50 FROM guard_events)")


def check_open(db):
    policy = config(db)
    if not policy.registration or policy.maintenance or any(count(db, k) for k in PAUSES):
        raise Limited("暂时停止注册，请稍后再试")
    if db.execute("SELECT COUNT(*) FROM platform_users").fetchone()[0] >= policy.users:
        raise Limited("平台注册名额已满")
    if count(db, 'registrations') >= policy.daily:
        raise Limited("今日注册名额已满，请明天再试")
    return policy


def usage(db, module):
    people, total = db.execute("""SELECT COUNT(DISTINCT owner_id), COUNT(*) FROM credentials
        WHERE module_id=?""", (module,)).fetchone()
    return dict(people=people, total=total)


def permitted(db, module, owner, role, audience):
    if role == "admin":
        return True
    row = db.execute("SELECT allowed FROM module_access WHERE module=? AND owner=?", (module, owner)).fetchone()
    if row and not row[0]:
        return False
    if audience == "selected":
        return bool(row and row[0])
    if audience == "existing":
        return bool(db.execute("SELECT 1 FROM credentials WHERE module_id=? AND owner_id=?",
                               (module, owner)).fetchone())
    return audience == "all"


def check_binding(db, module, owner):
    user = db.execute("SELECT role,enabled FROM platform_users WHERE id=?", (owner,)).fetchone()
    audience = db.execute("SELECT audience FROM module_audience WHERE module_id=?", (module,)).fetchone()
    if (not user or not user[1] or not audience or audience[0] == "paused"
            or not permitted(db, module, owner, user[0], audience[0])):
        raise Limited("此模块暂不接受绑定")
    if count(db, "pause") or (config(db).maintenance and user[0] != "admin"):
        raise Limited("保护模式中，暂缓新增绑定")
    quota = config(db, module)
    own = db.execute("SELECT COUNT(*) FROM credentials WHERE owner_id=? AND module_id=?", (owner, module)).fetchone()[0]
    current = usage(db, module)
    if not own and (audience[0] == "existing" or current["people"] >= quota.people):
        raise Limited("模块暂无新用户名额")
    if current["total"] >= quota.total or own >= quota.each:
        raise Limited("模块绑定账号数量已达上限")
