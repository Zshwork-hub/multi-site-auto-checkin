# 个人多网站自动签到系统

用 Python 和 GitHub Actions 为个人账号签到。默认每天北京时间 **07:15** 触发，也可手动运行。结果通过 PushPlus 发送到微信。

`main.py` 自动发现并执行 `signers/` 中的签到模块。米游社模块自动查询原神、崩坏：星穹铁道、绝区零、崩坏学园 2、崩坏 3、未定事件簿和星布谷地的国服角色。同一游戏的多个角色会逐个处理，今日已签到按成功处理。

项目的配置和工作流设计参考 [bailanjo-auto-check-in](https://github.com/LinVireo/bailanjo-auto-check-in)。

## GitHub Actions 部署

1. Fork 仓库。进入 **Settings → Secrets and variables → Actions → New repository secret** 添加下列配置。
2. 在 **Actions** 中启用 **Daily multi-site check-in**。
3. 点击 **Run workflow** 手动验证，在微信查看 PushPlus 报告。GitHub 的定时任务可能排队延迟。

| Secret | 用途 |
| --- | --- |
| `PUSHPLUS_TOKEN` | PushPlus 个人 Token，在 [PushPlus](https://www.pushplus.plus/) 绑定微信后获取 |
| `COOKIE_MIHOYO` | 单个米游社账号的 Cookie |
| `COOKIES_JSON` | 额外账号的完整 Cookie，或按站点组织的 Cookie 列表 |
| `COOKIES_JSON_EXTRA` | 可选的额外 Cookie 或站点列表 |
| `ACCOUNTS_JSON` | 可选的带备注账号列表 |

米游社凭据至少填写一项，多个来源可以并存，重复 Cookie 会自动去重。登录后可在浏览器开发者工具的 **Network → Request Headers** 中获取 Cookie。登录失效时更新对应 Secret。遇到验证码时，在米游社 App 完成验证后再运行。

公开 Actions 日志展示站点状态、汇总和推送结果。角色和错误明细可在微信报告中查看。Cookie、Token、登录二维码和本地数据库应保存在个人环境中。

### 多账号

`COOKIE_MIHOYO` 填写第一个账号的完整单行 Cookie。额外账号可以直接粘贴到 `COOKIES_JSON` 或 `COOKIES_JSON_EXTRA`，也可以用一个 Secret 保存多个账号。

```json
{"mihoyo":["第一个 Cookie","第二个 Cookie"]}
```

`ACCOUNTS_JSON` 支持为账号添加备注。

```json
[
  {"name":"主账号","mihoyo":{"cookie":"第一个 Cookie"}},
  {"name":"副账号","COOKIE_MIHOYO":"第二个 Cookie"}
]
```

仓库已有自定义名称的额外 Cookie Secret 时，可以在 `MIHOYO_EXTRA_SECRET_NAME` 中填写该 Secret 的名称，沿用原有配置。

## 本地运行

需要 Python 3.9 或更高版本。以 PowerShell 为例，在项目目录运行下列命令。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:PUSHPLUS_TOKEN = "你的 PushPlus Token"
$env:COOKIE_MIHOYO = "你的米游社 Cookie"
python main.py
```

在 macOS 或 Linux 上用 `source .venv/bin/activate` 激活虚拟环境，用 `export` 设置同名变量。详细日志保存在本地 `logs/checkin.log`。全站签到和推送成功时退出码为 `0`，有失败时为 `1`。

## 扩展与测试

在 `signers/` 新增模块，定义一个无需参数、以 `sign_` 开头的函数，并返回 `(bool, str)`。`signers/mihoyo.py` 提供了多账号、角色发现和签到结果处理的示例。新模块需要凭据时，从环境变量读取，并在工作流的 **Run check-in** 步骤传入相应 Secret。

```bash
python -m unittest discover -s tests -v
```
