"""手动保存模块凭据的本地命令。

使用前设置 PLATFORM_MASTER_KEY。可用 Fernet.generate_key() 生成一次并妥善保存。
"""

from __future__ import annotations

import argparse
import getpass
import os

from cryptography.fernet import Fernet

from .core.storage import SQLitePlatformStore
from .core.users import UserStore


def main() -> int:
    parser = argparse.ArgumentParser(description="在本机加密保存签到模块的登录凭据")
    parser.add_argument("--module", default="mihoyo", help="模块 ID")
    parser.add_argument("--name", default="手动账号", help="账号显示名称")
    parser.add_argument("--database", default="data/platform.db", help="SQLite 文件路径")
    parser.add_argument("--user", help="多人模式的平台用户名")
    parser.add_argument("--password-login", action="store_true", help="输入账号和密码")
    parser.add_argument("--replace", metavar="ID", help="更新指定凭据，保留运行记录")
    args = parser.parse_args()

    master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
    if not master_key:
        raise SystemExit("请先设置 PLATFORM_MASTER_KEY")
    try:
        Fernet(master_key)
    except Exception as exc:
        raise SystemExit("PLATFORM_MASTER_KEY 不是有效的 Fernet 密钥") from exc

    try:
        store = UserStore(SQLitePlatformStore(args.database, master_key)).command_store(args.user)
    except ValueError as exc:
        parser.error(str(exc))
    credential_id = args.replace
    try:
        if args.password_login:
            email = getpass.getpass("登录账号（不会回显）：")
            password = getpass.getpass("密码（不会回显）：")
            if credential_id:
                store.replace_password(credential_id, args.module, email, password)
            else:
                credential_id = store.save_password(args.module, args.name, email, password)
        else:
            cookie = getpass.getpass("Cookie（不会回显）：")
            if credential_id:
                store.replace_cookie(credential_id, args.module, cookie)
            else:
                credential_id = store.save_manual_cookie(args.module, args.name, cookie)
    except (ValueError, KeyError) as exc:
        raise SystemExit(str(exc)) from None
    print(f"凭据已加密保存，ID：{credential_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
