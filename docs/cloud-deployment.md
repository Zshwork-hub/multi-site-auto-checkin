# 多人签到台云端部署

可使用 Oracle Cloud Always Free Linux 主机。开通时核对实例和存储的 Always Free 标记。免费实例受区域容量限制，低使用率实例也可能被回收。[Oracle 免费资源](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

## 启动

准备能使用 Docker Engine 和 Docker Compose v2 的主机，以及指向主机的域名。开放 TCP 80 和 443 供 Caddy 签发证书和提供 HTTPS。[Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https)

检出包含 `compose.yaml` 的版本。在项目目录生成配置，再把示例域名改为实际域名。对已有部署，复用原来的配置和密钥。

```sh
umask 077
(
  set -C
  python3 -c 'from secrets import token_urlsafe; print("PLATFORM_MASTER_KEY=" + token_urlsafe(32) + "=")' > .env
) &&
cat >> .env <<'EOF'
PLATFORM_PUBLIC_HOST=checkin.example.com
PLATFORM_SCHEDULER=0
EOF
chmod 600 .env
```

```sh
docker compose build
docker compose run --rm checkin python -m backend.init_admin
docker compose up -d
docker compose ps
```

用实际 HTTPS 地址登录，打开「管理台」生成邀请。用另一个浏览器会话注册，绑定自己的米游社账号并测试微信通知。测试消息显示已提交后，到微信核对送达。

## 定时试运行

在「管理台 → 模块与任务调度」配置开放范围、执行时间和定时开关。米游社默认 07:15。Aivalux 默认仅管理员可用，签到默认 07:15，红包预设 09:30，可独立启用。

准备启用云端调度时，在 `.env` 中设置 `PLATFORM_SCHEDULER=1` 后运行 `docker compose up -d`。一套数据库只运行一个应用实例。使用独立测试账号试跑，避免同一个账号同时由旧工作流和新版领取红包。先用两个用户验证数据隔离，随后用约 10 个账号试跑一周，再切换正式任务。

普通签到在计划后两小时内允许补跑，红包启动窗口为五分钟。同一用户的同一任务每天定时执行一次。若运行中断，页面会显示状态，用户可在确认站点结果后手动运行。当天已经启动过的任务在下一天使用修改后的时间。

## 备份与恢复

在云主机私密目录执行，生成一致的 SQLite 快照。

```sh
umask 077
docker compose exec -T checkin python -m backend.backup /tmp/platform-backup.db
docker compose cp checkin:/tmp/platform-backup.db ./platform-backup.db
chmod 600 platform-backup.db
docker compose exec -T checkin rm /tmp/platform-backup.db
```

将备份和主密钥分别保存在离开主机也能取回的私密位置。迁移时复用主密钥，新主机先设 `PLATFORM_SCHEDULER=0`。在空数据卷恢复快照，然后登录核对用户、绑定、调度和历史。

```sh
docker compose build
docker compose run --rm -T checkin python -c 'import shutil, sys; from pathlib import Path; output = Path("/app/data/platform.db").open("xb"); shutil.copyfileobj(sys.stdin.buffer, output); output.close()' < platform-backup.db
docker compose up -d
```

切换域名和调度时，先停旧实例的调度，再启用新实例的调度。使用原密钥可继续读取已有的站点凭据和推送码。
