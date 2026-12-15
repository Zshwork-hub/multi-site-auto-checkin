"""启动平台 Web API。"""

from __future__ import annotations

import argparse
import os

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="启动个人签到平台 API")
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost"))
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(
        "backend.web.app:create_app", host=args.host, port=args.port, factory=True, access_log=False,
        forwarded_allow_ips=os.getenv("PLATFORM_TRUSTED_PROXIES", "127.0.0.1"),
        timeout_graceful_shutdown=35, workers=1, limit_concurrency=100,
    )


if __name__ == "__main__":
    main()
