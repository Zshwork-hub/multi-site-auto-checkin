# 新版签到平台

`main` 分支提供 Web 签到台。以下为本机调试步骤，服务器安装请参阅[云端部署](cloud-deployment.md)。

## 已实现

- `backend/core/plugin.py` 定义统一签到模块接口
- `backend/core/models.py` 定义模块、任务、账号、运行记录和任务明细模型
- `backend/core/registry.py` 提供模块注册中心
- `backend/core/storage.py` 使用 SQLite 保存账号元数据和运行记录，并用 Fernet 加密凭据
- `backend/modules/mihoyo/adapter.py` 将现有米游社角色发现和签到逻辑接入统一模块接口
- `backend/manage_credentials.py` 提供本地手动 Cookie 保存命令

## 生成主密钥

主密钥只保存到部署环境变量，不写入仓库和数据库。

```powershell
$env:PLATFORM_MASTER_KEY = (python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
```

同一数据库在每次启动管理台、调度器或命令行工具时都需要使用同一主密钥。请将密钥保存在可信的密码管理器或部署环境中。

## 本地管理台

1. 在项目目录安装 `requirements.txt` 中的依赖。在 PowerShell 中设置已有的 `PLATFORM_MASTER_KEY`。首次使用时按上节生成并保存密钥。
2. 运行 `python -m backend.web.server`，然后在同一台电脑上打开 [个人签到台](http://127.0.0.1:8000/)。管理台使用 `data/platform.db`，如需使用指定的数据库，启动前设置 `PLATFORM_DATABASE`。
3. 点击「绑定米游社账号」，输入可选备注，选择登录方式并按页面提示操作。
4. 登录保存后会自动查询游戏角色。用「更新游戏角色」重新查询，用「更新登录」替换已有账号的凭据。
5. 点击「运行此账号」或「全部签到」，在「运行记录」查看角色明细。

管理台只接受本机访问。关闭管理台进程会结束正在进行的扫码会话，已保存的登录和历史记录仍保存在数据库中。日常定时任务由独立调度器执行。

## 多人模式本机验收

在使用同一主密钥的 PowerShell 窗口中，给多人验收选一个独立的数据库。

```powershell
$env:PLATFORM_DATABASE = "data/multiuser.db"
python -m backend.init_admin
$env:PLATFORM_MULTIUSER = "1"
python -m backend.web.server --port 8001
```

打开 [多人签到台](http://127.0.0.1:8001/) 登录管理员账号，在「管理台 → 平台设置」确认注册开关。使用另一个浏览器会话点击「立即注册」，完成图形验证码后绑定账号。

为已有本机数据库初始化管理员时，原凭据和运行记录会归到该管理员名下。初始化前先停止使用该数据库的本机服务和调度器，并保留数据库及主密钥的备份。

在「管理台」可配置模块开放范围和每日执行时间。在「通知设置」填入个人 PushPlus 推送码，保存后发送测试。运行记录只在自己的账号内可见，管理员可以只读排查。多人模式下设置 `PLATFORM_SCHEDULER=1` 后由 Web 服务执行定时任务。公网部署参见 [云端部署](cloud-deployment.md)。

在多人数据库中使用命令行保存凭据、扫码绑定或手动运行任务时，添加 `--user 平台用户名` 指定操作的用户。

## 保存手动 Cookie

```powershell
python -m backend.manage_credentials --module mihoyo --name "米游社账号一" --database data/platform.db
```

命令会隐藏输入内容。Cookie 加密后写入 SQLite，账号列表和运行记录不会包含 Cookie 原文。

## 手动运行任务

在设置 `PLATFORM_MASTER_KEY` 后，可以手动执行米游社任务：

```powershell
python -m backend.run_task mihoyo.game_checkin --database data/platform.db
```

执行器会重新发现凭据对应的角色，将角色元数据写入数据库，然后按角色创建运行记录和明细。

## 启动调度器

调度器默认使用北京时间每天 07:15 执行新平台的米游社任务：

```powershell
python -m backend.run_scheduler --database data/platform.db --task-id mihoyo.game_checkin --hour 7 --minute 15
```

仅单用户独立调度需要在环境中设置 `PUSHPLUS_TOKEN` 并添加 `--notify` 来发送通知。多人版请使用 Web 内置调度与个人通知，不要同时启动独立调度器。

可重复传入 `--daily 任务ID=HH:MM` 来配置多个每日任务。传入 `--daily` 时，调度器使用该列表中的任务和北京时间。

## Aivalux 本机配置

使用与管理台相同的主密钥和数据库，然后在本机终端输入登录账号和密码。

```powershell
python -m backend.manage_credentials --module aivalux --password-login --name "Aivalux" --database data/platform.db
```

命令会隐藏账号和密码的输入。保存后会显示凭据 ID。更新登录时在同一命令后加 `--replace ID`，可保留运行记录。

常驻调度时分别设置签到和红包的时间。需要暂停一项任务时，只保留要启用的 `--daily` 选项。

```powershell
python -m backend.run_scheduler --database data/platform.db `
  --daily mihoyo.game_checkin=07:15 `
  --daily aivalux.daily_checkin=07:15 `
  --daily aivalux.red_packet=09:30 --notify
```

## 米游社二维码登录

二维码登录会话只保存在当前进程内。确认登录后，服务会从同一个 HTTP 会话收集登录 Cookie，并通过 Fernet 加密后写入 SQLite。

```powershell
python -m backend.qr_login --database data/platform.db --name "米游社二维码账号"
```

命令会生成二维码图片并打印保存路径。用米游社 App 扫码确认后，程序会轮询登录状态，保存成功后删除二维码图片。二维码默认有效期为 180 秒，轮询间隔默认 2 秒。

二维码登录使用米游社网页 Passport 接口，接口状态包括未扫码、已扫码和已确认。二维码 ticket、设备 ID 和登录 Cookie 不会写入日志。

## 二维码登录 HTTP API

安装依赖后，可以启动本地 API：

```powershell
python -m backend.web.server --host 127.0.0.1 --port 8000
```

接口包括：

```text
POST /api/modules/mihoyo/qr/start
POST /api/modules/mihoyo/qr/{session_id}
POST /api/modules/mihoyo/qr/{session_id}/cancel
```

`start` 返回二维码 PNG 的 Base64 内容和会话 ID。客户端使用 `session_id` 轮询状态，确认成功后响应会返回加密凭据的 ID。API 不返回 ticket、设备 ID 或 Cookie 原文。
