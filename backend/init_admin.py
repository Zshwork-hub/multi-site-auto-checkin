"""在本机终端初始化多人签到台的管理员。"""

import argparse
import getpass
import os

from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore


def main() -> int:
    parser = argparse.ArgumentParser(description="初始化签到台管理员")
    parser.add_argument("--database", default=os.getenv("PLATFORM_DATABASE", "data/platform.db"))
    args = parser.parse_args()
    key = os.getenv("PLATFORM_MASTER_KEY", "").strip()
    if not key:
        parser.error("请先设置 PLATFORM_MASTER_KEY")
    users = UserStore(SQLitePlatformStore(args.database, key.encode("ascii")))
    if users.initialized():
        parser.error("平台管理员已初始化")
    username = input("管理员用户名（3～16 个字符，字母或汉字开头）：")
    password = getpass.getpass("管理员密码（15～64 个字符，避免常见或重复密码）：")
    if password != getpass.getpass("再次输入管理员密码："):
        parser.error("两次输入的密码不一致")
    try:
        users.create_admin(username, password)
    except ValueError as exc:
        parser.error(str(exc))
    print("管理员已创建")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
