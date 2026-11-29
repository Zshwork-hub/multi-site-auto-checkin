"""手动保存模块凭据的本地命令。

使用前设置 PLATFORM_MASTER_KEY。可用 Fernet.generate_key() 生成一次并妥善保存。
"""

from __future__ import annotations

import argparse
import getpass
import os

from cryptography.fernet import Fernet

from .core.storage import SQLitePlatformStore


def main() -> int:
    parser = argparse.ArgumentParser(description="保存签到模块的手动 Cookie")
    parser.add_argument("--module", default="mihoyo", help="模块 ID")
    parser.add_argument("--name", default="手动账号", help="账号显示名称")
    parser.add_argument("--database", default="data/platform.db", help="SQLite 文件路径")
    args = parser.parse_args()

    master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
    if not master_key:
        raise SystemExit("请先设置 PLATFORM_MASTER_KEY")
    try:
        Fernet(master_key)
    except Exception as exc:
        raise SystemExit("PLATFORM_MASTER_KEY 不是有效的 Fernet 密钥") from exc

    cookie = getpass.getpass("Cookie（不会回显）：")
    store = SQLitePlatformStore(args.database, master_key)
    credential_id = store.save_manual_cookie(args.module, args.name, cookie)
    print(f"凭据已加密保存，ID：{credential_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
