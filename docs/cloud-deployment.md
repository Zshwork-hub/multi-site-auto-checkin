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

- 工作台显示「调度在线」和最近成功巡检的北京时间。每 5 秒巡检一次，最近一次报错、调度暂停或超过 60 秒未成功都会提示。配置了定时服务时，`GET /health` 需要至少一次成功巡检才返回 200，启动中或异常时返回 503。关闭定时时只检查 Web 可用性。
- 「今日定时成功」只统计当天已登记的原计划。它与当前调度状态、补签后的个人结果分别统计。错过定时可从「今日 → 查看异常记录」按天核对。
- 在「管理台 → 运行维护 → 查看版本」查看当前版本及它在本库启用的时间。点「检查更新」时，服务器查询公开的 GitHub 正式版，缓存 1 分钟。网络失败会显示检查失败。此操作只查版本，实际切换由主机的更新器完成。
- 「通知记录」区分排队、重试和失败。需要在登录首页显示备案号时设置 `PLATFORM_ICP_NUMBER`。

## 备份与恢复

### 每日备份

多人服务启动时检查当天备份，之后每 15 分钟检查一次。每个北京时间自然日自动创建一份，调度关闭时也有效。SQLite 在线快照排除会话、重置链接和登录尝试记录，校验完整性及凭据可解密性，再用主密钥加密。恢复库位于数据库旁，默认是 `/app/data/platform.db.recovery.sqlite3`。不要把它、主密钥或任何数据库提交到代码仓库。

| 类型 | 保留上限 | 创建时机 |
| --- | --- | --- |
| 自动 | 7 份 | 当天首次检查 |
| 手动 | 3 份 | 「立即备份」，两次至少间隔 60 秒 |
| 恢复前 | 2 份 | 改写在线配置前 |

以上均只保留北京时间当天和前六天。过期快照在下次检查时清理。运行记录在主库内也只保留这 7 天，恢复时再次按日期截断。备份状态异常会在工作台提示。为控制小内存主机的开销，数据库超过 64 MiB 或磁盘余量不足时，程序会停止创建新快照。可使用 `python -m backend.backup 目标文件` 在容器内生成一致的 SQLite 副本，另行安全保管。该命令直接复制源库，默认源库含会话等敏感信息。

### 在线恢复配置和记录

1. 在「运行维护 → 管理备份」校验目标快照，核对备份时间、用户数、绑定数和记录数。
2. 从弹窗进入「平台设置 → 负载与维护」，开启维护模式并保存。等运行任务与通知处理结束，再回到备份列表校验并继续。
3. 输入页面指定的确认文字和当前管理员密码。系统重新校验会话与快照，在写入前自动备份。如果安全备份失败，当前数据保持原样。
4. 核对全局时间、定时开关、名额、操作限制和最近 7 天的记录，确认后关闭维护模式。

在线恢复仅补回现有用户缺失的记录，保留后续新记录。账号、密码、绑定、推送码、访问权限、模块范围、个人设置和注册开关均不覆盖。恢复不会重发通知或重新执行历史任务。

### 保存异机副本

本机备份与主库共用数据卷。主机或磁盘损坏时需要异机副本。先在站内创建并校验最新备份，再在私密目录用以下命令导出整份加密恢复库。每次使用新的文件名，复制成功后将文件转存到另一台受信任的设备，并将原 `PLATFORM_MASTER_KEY` 另行保管。

```sh
umask 077
name="vault-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
docker compose exec -T checkin python -m backend.backup "/tmp/$name" --database /app/data/platform.db.recovery.sqlite3 &&
docker compose cp "checkin:/tmp/$name" "./$name" &&
chmod 600 "./$name" &&
docker compose exec -T checkin rm "/tmp/$name"
```

用户注销或管理员删除用户时，当前恢复库会同步登记该用户随机 ID 的摘要。还原时排除这些用户。已提前导出的异机副本与旧发布快照不会收到后来的删除信息。及时轮换并清理旧副本，跨机恢复前核对删除情况，避免旧资料重新启用。

### 整库恢复演练或迁移

在隔离主机使用相同版本和主密钥，先设 `PLATFORM_SCHEDULER=0`，只允许管理员访问。使用**全新空数据卷**，不要先初始化账号。下例将最近导出的副本命名为 `vault.sqlite3`，用独立的 Compose 项目创建新卷。不要在同一生产主机上让两个项目争用 HTTP 端口。

```sh
export COMPOSE_PROJECT_NAME=checkin-restore
docker compose build
docker compose run --rm --no-deps -T checkin python -c 'import os, shutil, sys; os.umask(0o077); f=open("/app/data/platform.db.recovery.sqlite3","xb"); shutil.copyfileobj(sys.stdin.buffer, f); f.close()' < vault.sqlite3
docker compose run --rm --no-deps -T checkin python -m backend.restore --archive /app/data/platform.db.recovery.sqlite3
```

从输出选择仍在保留期内的快照 ID。还原命令拒绝覆盖已有目标，密钥错误或校验失败时不会替换现有数据库。

```sh
read -r -p '快照 ID ' snapshot
docker compose run --rm --no-deps -T checkin python -m backend.restore \
  --archive /app/data/platform.db.recovery.sqlite3 --snapshot "$snapshot" --output /app/data/platform.db
docker compose up -d
```

整库恢复以备份时点为准，密码和权限也会回到该时点。恢复后强制维护模式，清除旧会话和密码重置链接，取消旧通知，将执行中的任务标记为中断。登录核对管理员、已删除用户、绑定、密码变动、计划及历史，再切换域名。确认旧实例停止调度后再解除维护，并开启新实例的定时服务。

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
