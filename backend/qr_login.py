"""命令行二维码登录入口。"""

from __future__ import annotations

import argparse
import base64
import os
import time
from pathlib import Path

from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore
from backend.modules.mihoyo.qr_login import MiHoYoQRLoginService


def main() -> int:
    parser = argparse.ArgumentParser(description="米游社二维码登录")
    parser.add_argument("--database", default="data/platform.db")
    parser.add_argument("--user", help="多人模式的平台用户名")
    parser.add_argument("--name", default="二维码账号")
    parser.add_argument("--qr-file", default="data/mihoyo-login.png")
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args()
    if args.interval < 0.5:
        raise SystemExit("--interval 不能小于 0.5 秒")

    master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
    if not master_key:
        raise SystemExit("请先设置 PLATFORM_MASTER_KEY")
    try:
        store = UserStore(SQLitePlatformStore(args.database, master_key)).command_store(args.user)
    except ValueError as exc:
        parser.error(str(exc))
    service = MiHoYoQRLoginService(store)
    started = service.start()
    qr_path = Path(args.qr_file)
    try:
        qr_path.parent.mkdir(parents=True, exist_ok=True)
        qr_path.write_bytes(base64.b64decode(started.qr_png_base64))
        print(f"二维码已保存到：{qr_path.resolve()}")
        print("请用米游社 App 扫码并确认，按 Ctrl+C 取消。")
        while True:
            status = service.poll(started.session_id, args.name)
            print(status.message)
            if status.status in {"Confirmed", "Expired", "Cancelled"}:
                return 0 if status.status == "Confirmed" else 1
            time.sleep(args.interval)
    finally:
        service.cancel(started.session_id)
        try:
            qr_path.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
