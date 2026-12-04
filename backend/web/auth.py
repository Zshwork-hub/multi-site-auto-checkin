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


def user_store(request: Request) -> UserStore:
    users = request.app.state.users
    if users is None:
        raise HTTPException(503, "存储未初始化")
    return users


def current_user(request: Request, users: UserStore = Depends(user_store)) -> User:
    user = users.get_session(request.cookies.get(COOKIE_NAME, ""))
    if user is None:
        raise HTTPException(401, "请登录签到台")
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


@router.post("/api/auth/login")
def login(form: LoginForm, request: Request, response: Response, users: UserStore = Depends(user_store)):
    result = users.login(form.username, form.password.get_secret_value())
    if result is None:
        raise HTTPException(401, "用户名或密码有误")
    return set_session(request, response, *result)


@router.post("/api/auth/register", status_code=201)
def register(form: RegistrationForm, request: Request, response: Response, users: UserStore = Depends(user_store)):
    try:
        user, token = users.register(form.code.get_secret_value(), form.username, form.password.get_secret_value())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return set_session(request, response, user, token)


@router.get("/api/auth/me")
def me(user: User = Depends(current_user)):
    return user.public()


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
def inspect_user(user_id: str, users: UserStore = Depends(user_store)):
    record = next((entry for entry in users.list_users(user_id) if entry["id"] == user_id), None)
    if record is None:
        raise HTTPException(404, "找不到该用户")
    store = users.store.for_user(user_id)
    return {
        "user": record,
        "bindings": store.list_credentials(),
        "accounts": store.list_accounts(),
        "runs": store.list_runs(20),
    }
