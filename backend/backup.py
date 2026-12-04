"""从正在使用的数据库生成一致的 SQLite 备份。"""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--database", type=Path, default=os.getenv("PLATFORM_DATABASE", "data/platform.db"))
    args = parser.parse_args()
    source = args.database.resolve()
    destination = args.destination.resolve()
    if not source.is_file():
        parser.error("找不到源数据库")
    try:
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
    except FileExistsError:
        parser.error("目标文件已存在")
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(destination)) as dest:
                src.backup(dest)
                if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("备份完整性校验失败")
    except Exception:
        destination.unlink()
        raise
    print("数据库备份已完成")


if __name__ == "__main__":
    main()
