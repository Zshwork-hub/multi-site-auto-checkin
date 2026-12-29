# 多人签到台云端部署

初次使用请先读 [README](../README.md)。下文适用于一台 Linux 主机上的多人 Web 服务。建议先关闭调度验收，确认绑定和时间后再启用。

## 启动

准备 Docker Engine、Docker Compose v2、Python 3 和指向主机的域名。开放 TCP 80 和 443 供 Caddy 签发证书和提供 HTTPS。[Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https)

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

首次启动默认开放注册。先用管理员登录，在「管理台 → 平台设置」确认是否开放注册及人数上限。仅供个人使用时，先限制外部访问并关闭注册。多人使用时，可用另一浏览器会话点「立即注册」验证注册、绑定和通知。

## 定时试运行

在「管理台 → 模块管理」配置开放范围、执行时间和定时开关。米游社默认 07:15。Aivalux 默认仅管理员可用，签到默认 07:15，红包预设 09:30，可独立启用。

在 `.env` 中设置 `PLATFORM_SCHEDULER=1` 后重新创建容器。直接从源码部署可执行 `docker compose up -d --build --wait`。使用自动发布的部署按下文「发布新版」中的维护命令操作。每套数据库只运行一个调度实例，避免重复执行。

普通签到在计划后两小时内允许补跑，红包启动窗口为五分钟。同一用户的同一任务每天定时执行一次。若运行中断，页面会显示状态，用户可在确认站点结果后手动运行。当天已经启动过的任务在下一天使用修改后的时间。

## 运行检查

- 在「管理台 → 工作台」确认定时服务已开启，留意错过定时、通知失败或资源保护。等待用户更新登录和系统自动重试单独列出。
- 用户可以在「今日 → 自动签到」核对下次计划，在「记录」按天和执行批次查询。手动补签只处理用户确认的当日角色，原定时记录仍保留。
- 「运行维护」展示最近检查、队列、通知记录、管理操作和数据库大小。要在登录首页显示备案号，可在部署环境中设置 `PLATFORM_ICP_NUMBER`。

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

## 发布新版

在准备上线的提交上创建并推送唯一的 `checkin-vX.Y.Z` 标签。普通分支推送只更新代码。

```bash
read -r -p '新版本标签（checkin-vX.Y.Z） ' tag
git tag "$tag" && git push origin "refs/tags/$tag"
```

在 GitHub Actions 查看「Publish check-in platform」。测试通过后，工作流构建 Linux amd64 镜像，并在 Releases 附上该版本的镜像摘要。首次发布时，在 GitHub Package settings 将镜像设为 Public，以便部署服务器匿名拉取。

在 Linux 主机用 systemd 定时执行 `deploy/update-release.py`。将脚本和同目录的 `compose.release.yaml` 安装到仅管理员可写的目录。将以下参数写入服务的 `ExecStart`，并按主机路径填写参数。每个已有的 Compose 文件都用一个 `--compose-file`，顺序与当前部署一致。

```text
/usr/bin/python3 /opt/checkin-release/update-release.py --repository OWNER/REPO --project /srv/checkin --compose-file compose.yaml --state /var/lib/checkin-release
```

已有本机访问入口时可传入 `--health-url`，用于在容器健康检查之外验证访问链路。建议每五分钟检查一次，服务需要 Docker 权限。首次安装前先启动既有的 Compose 实例。

如果 GHCR 下载不稳定，给更新程序加 `--source-fallback`。拉取失败时，程序通过 `curl` 下载不可变发布清单指定提交的源码，在临时目录内构建。可用 `--pip-index-url` 指定主机可访问的 HTTPS 软件包镜像。

自动更新器将当前镜像记录在状态目录的 `compose.active.yaml`。已有部署需更新服务器上的更新脚本，再由定时器或服务运行一次生成此文件。修改环境配置后，沿用服务里的项目目录和全部 Compose 文件，最后加上该文件，并在同一把锁下重新创建容器。下面是单个基础文件的示例。

```sh
sudo flock /var/lib/checkin-release/update.lock docker compose --project-directory /srv/checkin \
  -f /srv/checkin/compose.yaml -f /var/lib/checkin-release/compose.active.yaml \
  up -d --no-build --pull never --wait
```

运行记录保留北京时间当天和前六天。服务会定期删除过期运行、角色明细和调度记录。SQLite 回收的页会用于后续写入，已有备份按各自的保存周期管理。

更新前会生成数据库快照 `before-release.db`，保留上个镜像。若新版启动或健康检查失败，自动换回先前镜像，并跳过同一个失败摘要。数据库快照可用于需要恢复数据的情况。可用 `journalctl -u checkin-release.service` 查看进度。账号与推送设置通过原数据卷和服务器密钥继续使用，数据库快照也只保存在服务器上。
