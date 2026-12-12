"""平台登录及管理员的邀请和只读用户查询。"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

from backend.core.storage import SQLitePlatformStore
from backend.core.users import SESSION_TTL, User, UserStore


COOKIE_NAME = "checkin_session"
router = APIRouter()


class LoginForm(BaseModel):
    username: str = Field(max_length=80)
    password: SecretStr = Field(max_length=128)


class RegistrationForm(LoginForm):
    code: SecretStr = Field(max_length=128)


class ResetForm(BaseModel):
    code: SecretStr = Field(max_length=128)
    password: SecretStr = Field(max_length=128)


class AccessForm(BaseModel):
    enabled: bool


def user_store(request: Request) -> UserStore:
    users = request.app.state.users
    if users is None:
        raise HTTPException(503, "存储未初始化")
    return users


def current_user(request: Request, users: UserStore = Depends(user_store)) -> User:
    user = users.get_session(request.cookies.get(COOKIE_NAME, ""))
    if user is None:
        raise HTTPException(401, "请登录签到台", headers={"X-Checkin-Session": "expired"})
    return user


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
    if not users.allow_auth_attempt(request.client.host if request.client else "unknown"):
        raise HTTPException(429, "尝试次数过多，请一分钟后重试")


@router.post("/api/auth/login", dependencies=[Depends(limit_auth)])
def login(form: LoginForm, request: Request, response: Response, users: UserStore = Depends(user_store)):
    result = users.login(form.username, form.password.get_secret_value())
    if result is None:
        raise HTTPException(401, "用户名或密码有误")
    return set_session(request, response, *result)


@router.post("/api/auth/register", status_code=201, dependencies=[Depends(limit_auth)])
def register(form: RegistrationForm, request: Request, response: Response, users: UserStore = Depends(user_store)):
    try:
        user, token = users.register(form.code.get_secret_value(), form.username, form.password.get_secret_value())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return set_session(request, response, user, token)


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
def create_reset(user_id: str, users: UserStore = Depends(user_store)):
    try:
        return {"code": users.create_reset(user_id)}
    except KeyError:
        raise HTTPException(404, "找不到可重置的用户") from None


@router.post("/api/auth/logout")
def logout(request: Request, response: Response, users: UserStore = Depends(user_store)):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        users.logout(token)
    response.delete_cookie(COOKIE_NAME)
    return {"status": "ok"}


@router.get("/api/admin/invites", dependencies=[Depends(admin_user)])
def list_invites(users: UserStore = Depends(user_store)):
    return users.list_invites()


@router.post("/api/admin/invites", status_code=201, dependencies=[Depends(admin_user)])
def create_invite(users: UserStore = Depends(user_store)):
    return users.create_invite()


@router.delete("/api/admin/invites/{invite_id}", dependencies=[Depends(admin_user)])
def revoke_invite(invite_id: str, users: UserStore = Depends(user_store)):
    if not users.revoke_invite(invite_id):
        raise HTTPException(404, "找不到可撤销的邀请")
    return {"status": "revoked"}


@router.get("/api/admin/users", dependencies=[Depends(admin_user)])
def list_users(q: str = "", users: UserStore = Depends(user_store)):
    return users.list_users(q[:80])


@router.get("/api/admin/users/{user_id}", dependencies=[Depends(admin_user)])
def inspect_user(user_id: str, request: Request, users: UserStore = Depends(user_store)):
    record = next((entry for entry in users.list_users(user_id) if entry["id"] == user_id), None)
    if record is None:
        raise HTTPException(404, "找不到该用户")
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
def set_user_access(user_id: str, form: AccessForm, users: UserStore = Depends(user_store)):
    try:
        users.set_enabled(user_id, form.enabled)
    except KeyError:
        raise HTTPException(404, "找不到可管理的平台用户") from None
    return {"enabled": form.enabled}
