<p align="center">
  <img width="100%" src="./assets/readme/today.svg" alt="个人签到台。米游社签到示例，每天 07:15 执行，今日已完成 2/2 个账号。">
</p>

# 个人签到台

给个人和小团队自托管的多账号签到工具。服务器按北京时间执行任务，关掉电脑也能继续运行。打开「今日」看完成进度，需要处理时再收微信提醒。

[使用签到台](#使用签到台) · [自己部署](#自己部署) · [管理模块](#管理模块) · [Web 版本源码](https://github.com/Zshwork-hub/multi-site-auto-checkin/tree/checkin-v0.2.0)

## 使用签到台

以**米游社**为例。一个平台用户可以绑定多个米游社账号，每个账号单独管理，游戏角色由系统查询。

1. **注册并登录**。打开管理员提供的网址，点「立即注册」，填写用户名、密码和图形验证码。
2. **绑定账号**。进入「账号」，点「绑定米游社账号」，用米游社 App 扫码确认。也可以选择短信、密码或 Cookie 登录。
3. **先跑一次**。展开角色列表，核对游戏和区服，再点「运行此账号」。在「今日」查看完成数量和定时状态。
4. **按需收提醒**。进入「更多 → 通知设置」，填入自己的 [PushPlus 推送码](https://www.pushplus.plus/)，选择「仅失败时推送」。发送测试后，到微信确认收到消息。

| 遇到的情况 | 在哪里处理 |
| --- | --- |
| 新建了游戏角色 | 在对应账号的「更多操作」里刷新角色 |
| 某个账号登录失效 | 仅对该账号执行「更新登录」，保留原有绑定 |
| 想查哪次没签上 | 在「运行记录」选账号，勾选「仅看失败」 |

记录保留北京时间当天及之前六天。可识别的游戏、角色和区服取决于米游社接口返回的结果。需要安全验证时，请本人完成。

## 自己部署

准备一台安装了 Docker Engine 和 Docker Compose v2 的 Linux 主机。将域名解析到这台主机，确保 TCP 80 和 443 可用。以下命令使用带 Web 服务的版本，适用于首次安装。

```bash
git clone --branch checkin-v0.2.0 --depth 1 https://github.com/Zshwork-hub/multi-site-auto-checkin.git
cd multi-site-auto-checkin
```

在项目目录用 Python 3 生成独立密钥和配置文件。先把示例域名换成自己的域名，已有 `.env` 时脚本会停止。

```bash
umask 077
python3 - <<'PY'
from secrets import token_urlsafe
with open(".env", "x") as config:
    print("PLATFORM_PUBLIC_HOST=checkin.example.com", file=config)
    print("PLATFORM_MASTER_KEY=" + token_urlsafe(32) + "=", file=config)
    print("PLATFORM_SCHEDULER=1", file=config)
PY
docker compose build
docker compose run --rm checkin python -m backend.init_admin
docker compose up -d
docker compose ps
```

用浏览器打开配置的 HTTPS 域名，以刚创建的管理员身份登录。Caddy 负责证书和 HTTPS，FastAPI 提供页面与接口，SQLite 数据保存在持久卷中。每个数据库只运行一个调度实例。

> **首次上线默认允许注册。** 如果只供自己使用，先限制外部访问，登录「管理台 → 平台设置」关闭注册，再开放站点。需要展示备案号时，在服务器的 `.env` 中设置 `PLATFORM_ICP_NUMBER` 后重新创建容器。

## 管理模块

| 管理台入口 | 可调整的内容 |
| --- | --- |
| 模块与调度 | 每个模块的开放范围、人数上限、账号总量、个人绑定上限和每日运行时间 |
| 用户 | 查询用户、暂停访问、生成密码重置链接 |
| 安全防护 | 注册限流、手动执行间隔、并发和队列上限 |
| 平台设置 | 用户总量、每日新增名额、注册开关和维护模式 |

同一用户绑定三个米游社账号，占用 **1 个用户名额和 3 个绑定名额**。解绑最后一个账号后释放用户名额。降低上限会限制新增，保留已有绑定。

## 数据与隐私

只在信任的服务器上绑定账号。平台管理员可以查看绑定备注、角色和运行详情。站点凭据与推送码加密保存，服务器维护者应将数据库备份和主密钥分开保管。不要把配置文件、登录二维码、Cookie、重置链接或含个人信息的截图提交到公开仓库。
