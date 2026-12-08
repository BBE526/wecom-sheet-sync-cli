# 在本机为同事开放管理工作台

指定的同事可以查看客户反馈，关联或创建表格、执行同步、处理或清空队列。工作台使用服务器 Windows 账号已有的企业微信 CLI 授权访问智能表。名单里的每个人都可操作这份数据库已配置的所有 B 总表。点击原表时，企业微信另行检查同事自己的文档访问权限。

## 服务器准备

1. 在服务器上用将来运行服务的 Windows 账号按照[正式企业接入步骤](../README.md#接入正式企业)授权并启动本机 8883 工作台，验证正式 A、B 表。
2. 使用组织认可的 Tailscale 网络，让服务器与同事的设备加入该网络。同事应登录自己的 Tailscale 账号。请网络管理员按操作人范围开放服务器的 HTTPS 端口，以下示例使用 8443，且要求网络已启用 HTTPS 证书。[设备访问说明](https://tailscale.com/docs/how-to/connect-to-devices) · [Serve 与登录身份](https://tailscale.com/docs/features/tailscale-serve)
3. 在服务器 PowerShell 运行 `tailscale serve status`，选择一个本机尚未用于其他 Serve 服务的 HTTPS 端口。

## 启动

在项目目录的第一个 PowerShell 窗口执行下列命令，将示例邮箱替换为授权操作人的实际 **Tailscale 登录邮箱**。新窗口要同时指定正式企业的 CLI 配置和工作台数据库。下例沿用第一步的正式配置。如果设置了自定义回复列和工单列，也请在共享服务窗口设置相同的环境变量。

```powershell
$env:WECOM_CLI_CONFIG_DIR = Join-Path $env:LOCALAPPDATA 'WeComSheetSync\production\wecom'
Remove-Item Env:WECOM_CLI_ACCESS_TOKEN -ErrorAction SilentlyContinue
$db = Join-Path $env:LOCALAPPDATA 'WeComSheetSync\production\workspace.sqlite3'
$serveName = ((tailscale status --json | ConvertFrom-Json).Self.DNSName).TrimEnd('.')
$serveOrigin = "https://${serveName}:8443"
.\.venv\Scripts\wecom-sheet-sync-share --db $db --origin $serveOrigin --operator "operator1@example.com" --operator "operator2@example.com"
```

共享后台独立监听本机 `127.0.0.1:8890`。在服务器的第二个 PowerShell 窗口启动私网 HTTPS 代理。

```powershell
tailscale serve --https=8443 http://127.0.0.1:8890
```

将命令打印的 `https://…ts.net:8443` 发给名单内的同事。其设备连接企业使用的 Tailscale 网络后即可打开工作台。未配置的登录邮箱会收到 403。Tailscale Serve 在 HTTPS 代理层提供登录身份。共享后台按完整邮箱检查，并核对写请求的网页来源。[Serve 命令](https://tailscale.com/docs/reference/tailscale-cli/serve)

## 运维

- 保持主机开机、联网，两个窗口运行。关闭共享时在两个窗口分别按 Ctrl+C。需要后台常驻时，由 IT 在已授权 CLI 的 Windows 用户身份下托管共享程序。
- 更换人员时，重启第一个窗口并调整 `--operator` 名单。8890 是 Tailscale Serve 的代理后端。8883 供本机访问，数据库与登录凭据保存在服务器上。
- 共享工作台与本地工作台使用同一份数据库，当前 B 总表也共享。一人切换总表后，其他操作人可以刷新页面确认目标。服务端会拒绝仍指向旧总表的提交。运行中的同步会持有任务锁。
- Tailscale 网络管理、Windows 软件安装与企业微信的文档授权属于不同权限。没有网络配置权限时，请 IT 协助第 2 步。
