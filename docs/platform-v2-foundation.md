# 平台核心第一阶段

本阶段在 `platform-v2-foundation` 分支开发，现有 `main` 分支和 GitHub Actions 继续使用原签到入口。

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

同一数据库后续读取凭据时必须使用同一主密钥。当前命令只负责保存凭据，账号发现和 Web 管理将在后续阶段接入。

## 保存手动 Cookie

```powershell
python -m backend.manage_credentials --module mihoyo --name "米游社账号一" --database data/platform.db
```

命令会隐藏输入内容。Cookie 加密后写入 SQLite，账号列表和运行记录不会包含 Cookie 原文。

## 平台任务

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

调度器当前只在独立分支中运行。新平台稳定前不修改旧工作流，也不删除旧 Secrets。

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
GET  /api/modules/mihoyo/qr/{session_id}
POST /api/modules/mihoyo/qr/{session_id}/cancel
```

`start` 返回二维码 PNG 的 Base64 内容和会话 ID。客户端使用 `session_id` 轮询状态，确认成功后响应会返回加密凭据的 ID。API 不返回 ticket、设备 ID 或 Cookie 原文。
