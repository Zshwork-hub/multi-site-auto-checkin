<p align="center">
  <img src="./assets/readme/today.svg" width="100%" alt="个人签到台 · 米游社示例。三个账号共八个角色，其中一个原神角色待补签。">
</p>

# 个人签到台

一台服务器可以按北京时间为多个账号自动签到。打开「今日」查看角色进度，登录失效时只需更新对应账号。微信提醒可以设置为仅在失败时发送。

[开始使用](#开始使用) · [自行部署](#自行部署) · [管理台](#管理台) · [备份与恢复](docs/cloud-deployment.md#备份与恢复) · [本地开发](docs/local-development.md)

## 开始使用

打开管理员提供的网址，右上角有图文手册和补签演示。以下以米游社为例。

1. **注册并登录**。使用签到台的用户名和密码。管理员可关闭注册或限制名额。
2. **绑定米游社**。在「账号」点「绑定米游社」，用米游社 App 扫码，或选择短信、账号密码、Cookie。登录后自动查找角色和区服。
3. **确认计划**。在「今日 → 自动签到」看下次执行时间。只要服务器和调度服务正常，关闭网页不影响执行。
4. **按需绑定微信**。点右上角头像，手机点「我的」。打开「通知设置」，填入自己的 [PushPlus 推送码](https://www.pushplus.plus/uc-account.html)。保存后发送测试，在微信确认收到了消息。

| 你想做什么 | 在哪里操作 |
| --- | --- |
| 看哪个角色还没签到 | 「今日」点游戏名，或切换到「按账号」 |
| 只补签未完成的角色 | 点「补签」并核对清单。仅适用于支持补签的任务和当日符合条件的角色 |
| 新建角色或更换登录 | 在账号卡上选「更新游戏角色」或「更新登录」 |
| 核对之前的失败 | 点周历日期，或在「记录」里按账号、任务和失败状态筛选 |
| 查明哪项任务错过定时 | 在「今日」选中任务，点「查看异常记录」核对原定时间 |
| 修改密码或注销 | 头像或「我的 → 账号与安全」。注销仅向普通用户开放 |

周历汇总全部任务，进度环只统计当前任务。只签了部分账号时仍有提醒。补齐全部角色后，周历显示完成，原定时结果仍可在记录中核对。可识别的角色和区服取决于米游社实际返回的结果，需要图形验证时请本人完成。

[看签到进度示例](backend/web/static/guide/checkin.png) · [电脑绑定](backend/web/static/guide/bind.png) · [手机绑定](backend/web/static/guide/bind-mobile.png) · [看通知设置](backend/web/static/guide/notifications.png)

## 自行部署

准备一台安装 Docker Engine、Docker Compose v2 和 Python 3 的 Linux 主机。将域名解析到这台主机，确保 Caddy 可以使用 TCP 80 和 443。只想在本机体验可以直接看[本地运行](docs/local-development.md)。

首次安装时，将示例域名换成自己的域名。下面的命令只创建新配置，已有 `.env` 时请沿用原来的主密钥。

```bash
git clone --depth 1 https://github.com/Zshwork-hub/multi-site-auto-checkin.git
cd multi-site-auto-checkin
umask 077
python3 - <<'PY'
from secrets import token_urlsafe
with open(".env", "x") as config:
    print("PLATFORM_PUBLIC_HOST=checkin.example.com", file=config)
    print("PLATFORM_MASTER_KEY=" + token_urlsafe(32) + "=", file=config)
    print("PLATFORM_SCHEDULER=1", file=config)
PY
```

```bash
docker compose build
docker compose run --rm checkin python -m backend.init_admin
docker compose up -d
docker compose ps
```

打开配置的 HTTPS 域名，用管理员账号登录。确认工作台显示「调度在线」，再检查模块的开放范围和执行时间。每个数据库只运行一个调度实例。

> 默认允许注册。如果只供自己使用，请先限制外部访问，登录后在「管理台 → 平台设置 → 注册与容量」关闭注册，再开放站点。

## 管理台

- **工作台**　先看需要自己处理的异常。「调度在线」表示最近巡检成功，「今日定时成功」单独统计原计划。
- **用户管理**　查找用户或角色、暂停访问、生成密码重置链接、删除普通用户。
- **模块管理**　选择每日执行时间，管理开放范围、人数、账号总量及个人绑定上限。
- **平台设置**　管理注册、限流、操作间隔、并发和队列。
- **运行维护**　查看版本与更新时间、检查新版本、校验和恢复备份。通知、管理操作和数据库用量按需展开。

一个用户在同一模块绑定三个账号，占一个用户名额和三个绑定名额。暂停访问保留数据和名额。需要永久删除时，核对用户名和绑定数量再确认。当前数据库中的个人数据会被清除，第三方账号不受影响。管理员不能删除自己或其他管理员。

## 数据与维护

- 只在信任的服务器上绑定账号。管理员可查看绑定备注、角色和运行详情。隐私模式用于遮挡屏幕上的个人信息，不能替代访问控制。
- SQLite 数据保存在持久卷中。站点凭据和推送码加密保存。数据库备份和主密钥应分开保管，切勿上传个人配置或登录信息。
- 运行记录保留北京时间当天和前六天。多人模式每天在同一数据卷创建加密备份，保留 7 天。请另存异机副本，防止整台主机或磁盘损坏。
- 普通用户需输入用户名和当前密码才能注销。所有会话随即失效，当前恢复库会排除已注销用户。手动导出的旧副本需要单独清理。详见[部署维护说明](docs/cloud-deployment.md)。
- 开发新站点可参考[模块接口](backend/core/plugin.py)、[米游社适配器](backend/modules/mihoyo/adapter.py)和[模块注册表](backend/modules/registry.py)。
