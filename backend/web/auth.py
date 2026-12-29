"""平台自助注册、登录与管理员用户管理。"""

from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

from backend.core.storage import SQLitePlatformStore
from backend.core.users import SESSION_TTL, LoginThrottled, User, UserStore
from backend.core import protection as guard
from .captcha import Captchas

captchas = Captchas()


COOKIE_NAME = "checkin_session"
router = APIRouter()


class LoginForm(BaseModel):
    # 历史账号仍可以使用注册时的登录信息。
    username: str = Field(min_length=1, max_length=40)
    password: SecretStr = Field(min_length=1, max_length=128)


class RegistrationForm(LoginForm):
    challenge: str = Field(max_length=64)
    answer: str = Field(max_length=8)


class ResetForm(BaseModel):
    code: SecretStr = Field(max_length=128)
    password: SecretStr = Field(max_length=128)


class AccessForm(BaseModel):
    enabled: bool


class CloseAccountForm(BaseModel, extra="forbid"):
    username: str = Field(min_length=1, max_length=40)
    current_password: SecretStr = Field(min_length=1, max_length=128)
    binding_count: int = Field(ge=0, strict=True)


class DeleteUserForm(BaseModel, extra="forbid"):
    username: str = Field(min_length=1, max_length=40)
    binding_count: int = Field(ge=0, strict=True)


def user_store(request: Request) -> UserStore:
    users = request.app.state.users
    if users is None:
        raise HTTPException(503, "存储未初始化")
    return users


def current_user(request: Request, users: UserStore = Depends(user_store)) -> Iterator[User]:
    user = users.get_session(request.cookies.get(COOKIE_NAME, ""))
    if user is None:
        raise HTTPException(401, "请登录签到台", headers={"X-Checkin-Session": "expired"})
    if user.role != "admin":
        with users.store._connection() as db:
            if guard.config(db).maintenance:
                raise HTTPException(503, "平台维护中，请稍后再试")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            with request.app.state.daily.user_write(user.id):
                # 等待登记时可能已经被删除或退出登录。
                if users.get_session(request.cookies.get(COOKIE_NAME, "")) != user:
                    raise HTTPException(401, "请登录签到台", headers={"X-Checkin-Session": "expired"})
                yield user
                return
    yield user


def owned_store(request: Request, user: User = Depends(current_user)) -> SQLitePlatformStore:
    return request.app.state.users.store.for_user(user.id)


def admin_user(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "需要管理员权限")
    return user


def set_session(request: Request, response: Response, user: User, token: str) -> dict[str, str]:
    response.set_cookie(COOKIE_NAME, token, max_age=SESSION_TTL, httponly=True,
                        samesite="strict", secure=request.url.scheme == "https")
    return user.public()


def limit_auth(request: Request, users: UserStore = Depends(user_store)):
    if not users.allow_auth_attempt(request.url.path + ":" + (request.client.host if request.client else "unknown")):
        raise HTTPException(429, "尝试次数过多，请一分钟后重试")


@router.post("/api/auth/login", dependencies=[Depends(limit_auth)])
def login(form: LoginForm, request: Request, response: Response, users: UserStore = Depends(user_store)):
    try:
        result = users.login(form.username, form.password.get_secret_value())
    except LoginThrottled as exc:
        raise HTTPException(429, str(exc), headers={"Retry-After": str(exc.seconds)}) from None
    if result is None:
        raise HTTPException(401, "用户名或密码有误")
    if result[0].role != "admin":
        with users.store._connection() as db:
            maintenance = guard.config(db).maintenance
        if maintenance:
            users.logout(result[1])
            raise HTTPException(503, "平台维护中，请稍后再试")
    return set_session(request, response, *result)


def registration_source(request: Request, users: UserStore = Depends(user_store)):
    with users.store._connection() as db:
        return guard.fingerprint(db, request.client.host if request.client else "unknown")


@router.get("/api/auth/captcha")
def captcha(users: UserStore = Depends(user_store), source=Depends(registration_source)):
    return captchas.issue(users.store, source)


@router.post("/api/auth/register", status_code=201, dependencies=[Depends(limit_auth)])
def register(form: RegistrationForm, request: Request, response: Response, users: UserStore = Depends(user_store)):
    source = registration_source(request, users)
    with users.store._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        policy = guard.check_open(db)
        if guard.count(db, "ban:" + source):
            raise guard.Limited("当前网络注册暂时受限，请稍后再试")
        flooded = not guard.hit(db, "signup-attempts", 60, 60)
        if flooded:
            guard.pause(db, "一分钟注册请求超过 60 次", registration_only=True)
    if flooded:
        raise guard.Limited("注册保护已开启，请稍后再试")
    try:
        if not captchas.verify(form.challenge, form.answer, source):
            raise ValueError("验证码错误或已失效，请重新输入")
        user, token = users.signup(form.username, form.password.get_secret_value(), source)
    except ValueError as exc:
        with users.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            guard.hit(db, "fail:" + source, policy.failures, 600)
            if guard.count(db, "fail:" + source) >= policy.failures:
                guard.hit(db, "ban:" + source, 1, policy.ban_minutes * 60)
            guard.hit(db, "failures", 1000000)
        raise HTTPException(400, str(exc)) from exc
    return set_session(request, response, user, token)


class ProfileForm(BaseModel, extra="forbid"):
    current_password: SecretStr = Field(max_length=128)
    username: str | None = Field(default=None, max_length=40)
    new_password: SecretStr | None = Field(default=None, max_length=64)


@router.put("/api/auth/profile", dependencies=[Depends(limit_auth)])
def update_profile(form: ProfileForm, response: Response, user: User = Depends(current_user),
                   users: UserStore = Depends(user_store)):
    try:
        users.update_profile(user, form.current_password.get_secret_value(), form.username,
                             form.new_password.get_secret_value() if form.new_password is not None else None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    response.delete_cookie(COOKIE_NAME)
    return {"status": "ok"}


@router.delete("/api/auth/me", dependencies=[Depends(limit_auth)])
def close_account(form: CloseAccountForm, request: Request, response: Response, user=Depends(current_user)):
    if user.role != "user":
        raise HTTPException(403, "管理员不能自助注销")
    try:
        request.app.state.daily.close_account(user, form.current_password.get_secret_value(), form.username,
                                              form.binding_count, request.cookies.get(COOKIE_NAME, ""))
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except (KeyError, ValueError) as exc:
        raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else "账号状态已变化") from None
    request.app.state.clear_pending_logins(user.id)
    response.delete_cookie(COOKIE_NAME)
    return {"status": "ok"}


@router.get("/api/auth/me")
def me(user: User = Depends(current_user)):
    return user.public()


@router.post("/api/auth/reset", dependencies=[Depends(limit_auth)])
def reset_password(form: ResetForm, users: UserStore = Depends(user_store)):
    try:
        users.reset_password(form.code.get_secret_value(), form.password.get_secret_value())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "ok"}


@router.post("/api/admin/users/{user_id}/reset", dependencies=[Depends(admin_user)])
def create_reset(user_id: str, users: UserStore = Depends(user_store), admin=Depends(admin_user)):
    try:
        return {"code": users.create_reset(user_id, actor=admin.id)}
    except KeyError:
        raise HTTPException(404, "找不到可重置的用户") from None


@router.post("/api/auth/logout")
def logout(request: Request, response: Response, users: UserStore = Depends(user_store)):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        users.logout(token)
    response.delete_cookie(COOKIE_NAME)
    return {"status": "ok"}




@router.get("/api/admin/users", dependencies=[Depends(admin_user)])
def list_users(q: str = "", users: UserStore = Depends(user_store)):
    return users.list_users(q[:80])


@router.get("/api/admin/users/{user_id}", dependencies=[Depends(admin_user)])
def inspect_user(user_id: str, request: Request, users: UserStore = Depends(user_store)):
    record = next((entry for entry in users.list_users(user_id) if entry["id"] == user_id), None)
    if record is None:
        raise HTTPException(404, "找不到该用户")
    from .operations import notifications
    store = users.store.for_user(user_id)
    bindings = store.list_credentials(include_paused=True)
    runs_by_binding = {}
    for binding in bindings:
        credential_id = binding["credential_id"]
        runs = store.list_runs(5, credential_id=credential_id)
        if runs and runs[0].batch_id:
            latest_batch = store.list_runs(credential_id=credential_id, batch_id=runs[0].batch_id)
            failure = next((run for run in latest_batch if run.status in {"failed", "interrupted"}), None)
            if failure and failure not in runs:
                runs.append(failure)
        runs_by_binding[credential_id] = runs
    return {
        "user": record,
        "bindings": bindings,
        "accounts": store.list_accounts(),
        "runs": store.list_runs(20),
        "runs_by_binding": runs_by_binding,
        "notifications": notifications(store, user_id, 0, False)[:5],
        "schedule_issues": request.app.state.settings.recent_schedule_issues(user_id),
    }


@router.get("/api/admin/users/{user_id}/runs/{run_id}", dependencies=[Depends(admin_user)])
def inspect_user_run(user_id: str, run_id: str, users: UserStore = Depends(user_store)):
    store = users.store.for_user(user_id)
    try:
        run = store.get_run(run_id)
    except KeyError:
        raise HTTPException(404, "找不到该运行记录") from None
    return {"run": run, "items": store.get_run_items(run_id)}


@router.put("/api/admin/users/{user_id}/access", dependencies=[Depends(admin_user)])
def set_user_access(user_id: str, form: AccessForm, users: UserStore = Depends(user_store), admin=Depends(admin_user)):
    try:
        users.set_enabled(user_id, form.enabled, actor=admin.id)
    except KeyError:
        raise HTTPException(404, "找不到可管理的平台用户") from None
    return {"enabled": form.enabled}


@router.delete("/api/admin/users/{user_id}")
def delete_user(user_id: str, form: DeleteUserForm, request: Request, admin: User = Depends(admin_user)):
    try:
        request.app.state.daily.delete_user(user_id, actor=admin.id, username=form.username,
                                            binding_count=form.binding_count)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except KeyError:
        raise HTTPException(404, "该用户已不存在，请刷新用户列表") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    request.app.state.clear_pending_logins(user_id)
    return {"status": "ok"}
