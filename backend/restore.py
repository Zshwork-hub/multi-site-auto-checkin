"""在全新的位置恢复加密快照。不会覆盖正在运行的数据库。"""
import argparse
import os
from pathlib import Path
import sqlite3

from .core.recovery import RecoveryError, _open, _today, _expired, recover_new


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--snapshot")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.snapshot) != bool(args.output):
        parser.error("还原时请同时指定 --snapshot 和 --output")
    try:
        if not args.snapshot:
            db = _open(args.archive)
            try:
                for row in db.execute("SELECT id, kind, day FROM snapshots WHERE created>=? ORDER BY seq DESC",
                                      (_expired(_today()),)):
                    print(*row)
            finally:
                db.close()
            return
        key = os.environ.get("PLATFORM_MASTER_KEY", "").strip()
        if not key:
            parser.error("请配置原主密钥")
        recover_new(args.archive, args.output, key.encode("ascii"), args.snapshot)
    except FileExistsError:
        parser.error("目标已存在，请指定新的数据库文件")
    except RecoveryError as exc:
        parser.error(str(exc))
    except (ValueError, OSError, sqlite3.Error):
        parser.error("请检查恢复库、主密钥、磁盘空间和目录权限")
    print("已重建数据库，维护模式已开启。请先停用定时服务，核对数据后再启用。")


if __name__ == "__main__":
    main()
