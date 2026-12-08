# 企业微信智能表同步工作台

一个由人手动触发的 CLI 和网页工作台。把多个客户 A 表连接到一张 B 总表，先预览，再执行同步。可按模板创建 A 表、批量关联已有表、查看人工队列，以及按日期汇总各客户表的未处理反馈。每张 A 表同时只关联一张 B 表。

## 在 Windows 安装

准备 Python 3.12 或更新版本、Node.js 18 或更新版本、Git，并用日后负责运行工作台的 Windows 用户执行以下命令。本项目通过企业微信官方 `@wecom/cli` 读写文档。这里使用经过联调的 1.3.4 版。[官方 CLI](https://github.com/WecomTeam/wecom-cli)

```powershell
git clone https://github.com/BBE526/wecom-sheet-sync-cli.git
Set-Location wecom-sheet-sync-cli
python -m venv .venv
.\.venv\Scripts\python -m pip install .
npm install --global @wecom/cli@1.3.4
```

## 接入正式企业

在同一个 PowerShell 窗口设置正式环境专用的工作目录。首次运行会建立空数据库。以后重新打开终端时，先重复下面的变量设置，再执行预览或启动服务。

```powershell
$prod = Join-Path $env:LOCALAPPDATA 'WeComSheetSync\production'
$env:WECOM_CLI_CONFIG_DIR = Join-Path $prod 'wecom'
Remove-Item Env:WECOM_CLI_ACCESS_TOKEN -ErrorAction SilentlyContinue
$db = Join-Path $prod 'workspace.sqlite3'
New-Item -ItemType Directory -Path $env:WECOM_CLI_CONFIG_DIR -Force | Out-Null
$cli = (Resolve-Path .\.venv\Scripts\wecom-sheet-sync.exe).Path
```

在手机企业微信切换到正式企业，确认「工作台 → 智能机器人」可用，再扫码配置机器人并检查授权状态。若企业限制创建或授权 API 模式机器人，请管理员开放所需成员范围。[官方 CLI 文档](https://github.com/WecomTeam/wecom-cli/blob/main/docs/cli-reference.md)

企业模式下机器人可能使用独立身份。请先在一组获准试点的 A、B 表验证机器人的搜索、读取和编辑权限。由文档所有者或管理员协助处理缺少的表权限，再批量接入其他表。[维护者对历史表权限的说明](https://github.com/WecomTeam/wecom-cli/issues/73)

```powershell
wecom-cli auth init
wecom-cli auth show --status
```

准备一张客户 A 表和一张 B 总表。从企微打开具体的数据子表再复制链接。B 的第一列应为可见的文本列「企业名称」，之后包含 A 的同名业务列及兼容类型。单选列应提供所用的同名选项。下面的 `setup` 会登记第一张 A 表和 B 表。

```powershell
$a = Read-Host '第一张 A 表的数据子表链接'
$b = Read-Host 'B 总表的数据子表链接'
& $cli --db $db setup --source-url $a --target-url $b
& $cli --db $db list
```

需要按模板建客户表时，再选择专用模板。首次固定的模板应恰有两条可区分的提示和示例，两个「背景/应用场景/痛点/需求描述」与「程度/优先级」均有值。它们会保留在新客户表，系统按规则将其排除同步。

```powershell
$template = Read-Host '客户模板的数据子表链接'
& $cli --db $db customer-template --url $template
& $cli --db $db serve --port 8883 --open
```

本机管理入口为 [总表工作台](http://127.0.0.1:8883/#clients)。企微认证、SQLite 工作库与 GitHub 账号分别管理。数据库保存客户关联、行配对、人工决定和运行历史。备份时先结束正在运行的任务，关闭使用该工作库的服务，再复制数据库。仓库只分发程序和模拟测试。

## 日常使用

- **总表工作台**可以按模板建客户表、预览变更、手动同步、暂停，或打开 A、B 原表。切换查看的总表后，客户仍归原 B。给客户更换 B 时，在客户详情操作。
- **表格关联**可以多选要同步的 A 表，也可以将表保存在「不接入」视图。首次接入只登记关联，首次执行同步才会写业务数据。
- **未处理反馈**按实际 A 表的反馈日期筛选，分别汇总「未处理」和空状态，可打开对应原表。模板预置行、空白占位行和长期忽略的记录会跳过。
- **人工队列**按问题分类。对有意不配对的反馈，可选择「以后忽略此条」，需要时恢复。字段冲突显示 A、B 两端的值供核对。
- **运行记录**展示预览、实际写入、预置行跳过情况以及需要处理的记录。可清空当前 B 下已结束的运行历史。

在另一终端可用同一套规则执行命令。先设置和启动服务时相同的变量，使用 `list` 输出的客户编号替换示例的 `1`。同一工作库的写任务会互斥。

```powershell
& $cli --db $db preview --client 1
& $cli --db $db sync --client 1
```

首次新增把 A 的业务值同步到 B，首列使用 A 文档标题。配对后，「主题」和「程度/优先级」支持两端修改。两端同时改同一格且取值不同时，进入人工队列。「状态」「处理回复」「回复截图」「工单链接」从 B 回写 A，其余客户采集字段由 A 写入 B。企业模板的回复列或工单列使用其他名字时，请在启动同步或管理服务的环境中设置两端共有的实际列名，再做首次预览。

```powershell
$env:WECOM_SHEET_REPLY_COLUMN = '处理回复'
$env:WECOM_SHEET_TRACKER_COLUMN = '工单链接'
```

新客户反馈的空白状态和程度会在首次正式同步时补为「未处理」和「一般」。模板的下拉选项可复制。新表行高请在企微原表选「行高 → 高」。

## 让同事使用

**都连公司 Wi-Fi，只需建表。** 在本机工作台选好正式 B 总表，双击项目目录的 `start-wifi-portal.cmd`，把窗口显示的局域网地址和访问码发给同事。同事用浏览器打开，输入访问码和企业名称即可按模板建表。[局域网启动步骤](docs/team-portal.md#局域网建表)

**需要按同事授权。** 在本机工作台选好 B 总表，双击项目目录的 `start-team-portal.cmd`。把同事的 Tailscale 登录邮箱分别填入「谁可以新建客户表」和「谁可以查看未处理反馈」两栏。同一个人需要两项权限，就在两栏都填。启动器显示服务就绪后，将私网 HTTPS 链接发给同事。[Tailscale 设置与权限说明](docs/team-portal.md#通过-tailscale-按同事分配权限)

需要授权同事关联现有表格、执行同步或处理人工队列时，可另行部署共享管理入口。[部署共享管理入口](docs/shared-admin.md)

## 验证安装

```powershell
.\.venv\Scripts\wecom-sheet-sync --help
.\.venv\Scripts\python -m unittest discover -s tests
$webTests = (Get-ChildItem tests -Filter '*.js').FullName
node --test $webTests
```

要查询当前版本的子命令参数，可运行 `wecom-sheet-sync <子命令> --help`。也可以通过 `python -m wecom_sheet_sync` 调用同一 CLI。
