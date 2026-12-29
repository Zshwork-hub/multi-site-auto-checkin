# 本地运行与模块开发

使用 Python 3.11。以下示例在项目根目录的 PowerShell 运行，公网安装见[部署维护说明](cloud-deployment.md)。

## 准备独立环境

```powershell
python -m venv .venv
& .venv/Scripts/python.exe -m pip install -r requirements.txt
```

为新数据库生成一次主密钥。请用密码管理器保存，重新启动时载入同一把密钥。已有数据库不要重新生成密钥。

```powershell
$env:PLATFORM_MASTER_KEY = (& .venv/Scripts/python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
```

## 体验完整签到台

选择独立的本地数据库。只在第一次启动前初始化管理员。默认关闭定时服务，适合查看界面和调试。

```powershell
$env:PLATFORM_DATABASE = "data/local-users.db"
$env:PLATFORM_MULTIUSER = "1"
$env:PLATFORM_SCHEDULER = "0"
& .venv/Scripts/python.exe -m backend.init_admin
& .venv/Scripts/python.exe -m backend.web.server --port 8001
```

打开[签到台](http://127.0.0.1:8001/)或[使用手册](http://127.0.0.1:8001/assets/guide.html)。在「管理台 → 平台设置」检查注册开关。账号绑定、手动签到和测试通知会连接真实服务，请使用有权操作的账号。

确认需要自动执行后，在启动前设 `$env:PLATFORM_SCHEDULER = "1"`，保持 Web 进程运行。一个数据库只使用一个调度实例。给已有单用户库初始化管理员会把原数据归入该管理员，请先停止旧进程、备份数据库和密钥。

## 单用户与命令行

单用户模式只供本机使用。新开终端，恢复该数据库的主密钥，将 `PLATFORM_MULTIUSER` 和 `PLATFORM_SCHEDULER` 都设为 `0`，并选择独立数据库。不能用多人数据库跳过登录。

```powershell
$env:PLATFORM_DATABASE = "data/local-single.db"
& .venv/Scripts/python.exe -m backend.web.server
```

打开 [127.0.0.1:8000](http://127.0.0.1:8000/) 管理绑定、手动执行和看记录。也可以在相同环境中选择以下命令。二维码登录和粘贴 Cookie 任选一种。多人库使用保存凭据、扫码或手动执行命令时，还需指定 `--user 平台用户名`。

```powershell
& .venv/Scripts/python.exe -m backend.qr_login --database $env:PLATFORM_DATABASE --name "米游社"
& .venv/Scripts/python.exe -m backend.manage_credentials --module mihoyo --name "米游社" --database $env:PLATFORM_DATABASE
& .venv/Scripts/python.exe -m backend.run_task mihoyo.game_checkin --database $env:PLATFORM_DATABASE
```

只有单用户模式需要单独运行调度器。可重复传入 `--daily 任务ID=HH:MM` 指定多个任务。如需通知，配置 `PUSHPLUS_TOKEN` 并添加 `--notify`。

```powershell
& .venv/Scripts/python.exe -m backend.run_scheduler --database $env:PLATFORM_DATABASE --daily mihoyo.game_checkin=07:15
```

## 接入新模块

1. 参考 [CheckinModule](../backend/core/plugin.py) 和[数据类型](../backend/core/models.py)，定义模块清单、任务和支持的登录方式。
2. 在 `backend/modules/` 实现凭据校验、账号发现、执行及返回结果。区分登录失效与部分查询失败，不把原始凭据、请求头或第三方响应写入日志和结果。
3. 在[注册表](../backend/modules/registry.py)注册模块。复用已有登录方式可沿用账号、调度和记录页面。特有的验证流程需额外接入登录适配。
4. 在临时数据库使用模拟模块验证权限、分批执行、异常恢复与通知。通过后再在「模块管理」设置开放范围和名额。

```powershell
& .venv/Scripts/python.exe -B -m unittest discover -s tests
```
