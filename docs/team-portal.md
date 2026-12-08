# 让同事新建客户表、查看未处理反馈

每位同事用自己的 Tailscale 账号打开同一个链接。你在服务器上填两份邮箱名单，工作台按登录身份显示对应页面。

| 同事需要的权限 | 「谁可以新建客户表」 | 「谁可以查看未处理反馈」 | 同事能做什么 |
| --- | --- | --- | --- |
| 只建表 | 填邮箱 | 留空 | 输入企业名称，按模板创建客户 A 表，自动关联到指定 B 总表，查看这次建表结果 |
| 只看未处理 | 留空 | 填邮箱 | 按已关联的 A 表和反馈日期筛选，查看「未处理」与空状态的数量，打开对应 A 表 |
| 两项都要 | 填邮箱 | 填同一邮箱 | 在新建客户表和未处理反馈两个页面间切换 |

两份名单之外的账号无法访问。同事点击「打开 A 表」时，企业微信会核对该同事自己的文档权限。若提示无权限，请文档所有者在企微原表向这位同事授予相应权限。

## 第一次准备

1. 在作为服务器的 Windows 电脑上完成项目安装、正式企业扫码授权和 B 总表接入。在本机总表工作台选中要给同事使用的 B。建表和读取反馈都使用这台电脑的正式企微身份。[正式企业接入步骤](../README.md#接入正式企业)
2. 如果开放建表，请准备正式 A 模板的数据子表链接。模板应含两条可区分的预置信息。已用 `customer-template` 固定模板的，可直接使用。
3. 让服务器和同事各自的设备登录公司允许的同一个 Tailscale 网络。同事只需提供各自的 **Tailscale 登录邮箱**。请网络管理员确认网络已启用 HTTPS，并允许相应设备访问服务器的 TCP 8444 端口。[Windows 安装](https://tailscale.com/download/windows) · [Tailscale Serve 身份与访问说明](https://tailscale.com/docs/features/tailscale-serve)

## 启动并发给同事

1. 用完成正式企业授权的 Windows 用户，在项目目录双击 `start-team-portal.cmd`。窗口会显示本次使用的 B 总表名称。
2. 按前面的表格填写两栏。每栏可填多个邮箱，用逗号分隔。某一栏没有人需要就直接按回车。首次开放建表时，如果窗口询问模板，粘贴正式 A 模板的数据子表链接。
3. 等 Tailscale 显示服务已就绪，把窗口打印的 `https://…ts.net:8444` 地址发给同事。共享期间保持电脑开机、联网，并保持该窗口运行。

按 Ctrl+C 可停止共享。要增加、移除同事或改权限，重新运行启动器并填入新的完整名单。要换一张 B，先停止共享，在本机工作台选中另一张 B，再启动同事入口。

## 在本机预览

可以在服务器上先查看同事将看到的页面。在项目目录打开 PowerShell，执行以下命令后打开本机预览。`viewer` 表示只看未处理，`creator` 为只建表，`both` 为两项均有。预览读取正式工作库，在建表页面提交会实际创建 A 表。[本机同事预览](http://127.0.0.1:8891)

```powershell
$productionDir = Join-Path $env:LOCALAPPDATA 'WeComSheetSync\production'
$env:WECOM_CLI_CONFIG_DIR = Join-Path $productionDir 'wecom'
Remove-Item Env:WECOM_CLI_ACCESS_TOKEN -ErrorAction SilentlyContinue
$db = Join-Path $productionDir 'workspace.sqlite3'
.\.venv\Scripts\wecom-sheet-sync-team --db $db --preview-role viewer
```
