# Muse2API Telegram Bot

一个面向 **Muse2API v1.6.20** 的完整 Telegram 机器人：支持流式对话、异步生图、4–30 秒视频、视频编辑/续拍、多参考素材、持久化任务队列，并提供 **Muse2API + Bot 同仓库 docker compose 一键部署**。

本项目的接口实现对齐上游 [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api) 的最新异步接口，并吸收了 [zam1238/muse2api-tg-bot](https://github.com/zam1238/muse2api-tg-bot) 的中文交互思路。

## 为什么比旧 Bot 更完善

| 能力 | 旧 Bot | 本项目 |
|---|---|---|
| Muse2API 版本 | 按旧接口写死 | 当前内置 **v1.6.20**，并对齐其最新接口 |
| 生图 | 同步请求，长耗时容易断 | `POST /v1/images/tasks` 异步任务 + 轮询 + `Idempotency-Key` |
| 视频时长/画幅 | 3–15 秒、最多两种画幅 | 4–30 秒、6 种画幅、视频编辑/续拍 |
| 参考素材 | 单图 | 最多 10 个图片/视频/音频/PDF/Word，相册批处理 |
| 上下文 | 内存保存，重启丢失 | SQLite 持久化上下文 + 流式回复（支持检索停顿与草稿替换快照） |
| 生成任务 | 进程内线程，重启丢失 | SQLite 任务队列，重启恢复；图片幂等重试 |
| 多用户 | 单 UID 白名单 | 用户白名单、独立 Cookie 管理员、全局并发上限、群聊可选 |
| 交互 | 简单内联按钮 | 命令菜单、设置面板、任务列表、快捷帮助 |
| 部署 | 手工装依赖/服务/HTTP 代理 | 自动构建 API + Bot，健康检查、数据卷、共享密钥 |
| 本地 Bot API 大文件 | 无 | 可选本地 Bot API，突破云端 50 MB 上传限制 |
| Cookie 自动导入 | 手工导入，重启后不会自动补 | 支持 `cookie-inbox` 文件夹启动/定时扫描，或私聊发送文件/Cookie 字符串 |

## 架构

```mermaid
flowchart LR
    U[Telegram 用户] -->|消息/媒体| T[Telegram Bot API]
    T --> B[tg-bot 容器]
    B -->|Bearer API Key<br/>chat / images/tasks / videos| M[muse2api 容器]
    M -->|Chromium 自动化| A[muse.ai 账号池]
    B --> D[(bot_data<br/>SQLite / 参考素材)]
    M --> V[(muse2api_data<br/>账号 / 媒体 / 任务 / Key)]
    V -. 只读挂载共享密钥 .-> B
```

- `tg-bot` 只通过内网 `http://muse2api:10625/v1` 访问 API。
- `muse2api` 默认只把管理面板映射到宿主机 `127.0.0.1:10625`。
- Bot 不依赖数据库服务，使用本地 SQLite，适合单实例部署。

## 快速开始

### 环境要求

- Docker Engine 24+、Docker Compose v2
- 建议至少 2 GB 内存（Muse2API 内含 Chromium）
- 一个 [@BotFather](https://t.me/BotFather) 创建的 Bot Token
- 一个已登录的 muse.ai 账号 Cookie（可放入 `cookie-inbox/`、私聊发送给 Bot，或在管理面板导入）

> 首次执行 `docker compose up -d --build` 会构建包含 Chromium 的 Muse2API 镜像，依据网络情况可能需要几分钟。

### 方式 A：一键脚本（推荐）

Linux / macOS：

```bash
git clone <your-repo-url> muse2api-tg-bot
cd muse2api-tg-bot
bash scripts/bootstrap.sh
```

Windows PowerShell：

```powershell
git clone <your-repo-url> muse2api-tg-bot
cd muse2api-tg-bot
.\scripts\bootstrap.ps1
```

脚本会：创建 `.env`、提示输入 Bot Token、生成并写入 `MUSE2API_KEY`、创建 `cookie-inbox/`、执行 `docker compose up -d --build`。

### 方式 B：手动

```bash
cp .env.example .env
# 编辑 .env，至少填写 TELEGRAM_BOT_TOKEN
# 建议把自己的 Telegram 数字 ID 同时写入 ALLOWED_USER_IDS 和 COOKIE_ADMIN_USER_IDS
# 建议同时填写 MUSE2API_KEY
docker compose up -d --build
```

如果 `MUSE2API_KEY` 留空，Muse2API 会生成密钥并保存到自己的数据卷，Bot 通过只读挂载自动读取。需要登录管理面板时，在宿主机执行：

```bash
docker compose exec muse2api cat /app/data/muse2api.key
```

不要把这个密钥发到群里、截图里或 Issue 中。

### 登录管理面板并导入账号

管理面板默认地址：<http://127.0.0.1:10625/admin>

如果部署在远程服务器，推荐 SSH 隧道：

```bash
ssh -L 10625:127.0.0.1:10625 user@your-server
```

然后在本机浏览器打开 `http://127.0.0.1:10625/admin`，粘贴 `.env` 中的 `MUSE2API_KEY`（或上面的自动生成密钥）。

### 获取 Muse Cookie

本项目不附带浏览器扩展，任选以下方式：

**方式 A：管理面板内置的扩展或油猴脚本（推荐）**

在管理面板的「获取 Cookie」页下载上游扩展或安装油猴脚本，按页面步骤导出/导入。扩展位置：`vendor/muse2api/extension/`，上游说明见 [Muse2API README](https://github.com/czg86389-hub/muse2api#-账号导入chrome-扩展--油猴脚本)。

**方式 B：手工复制 Cookie 字符串**

在已登录 muse.ai 的浏览器中打开开发者工具 → Network，找到任意 `muse.ai` 请求，复制请求头中的 `Cookie` 值（至少包含 `hatch_sess`）。也可以使用其他可信的 Cookie 导出工具。把得到的 Cookie 字符串保存为 `.txt` 文件，或直接发送给 Bot（见下一节）。

无论使用哪种方式，导入后请到账号池点击「测试」确认账号可用。

> 机器人不会替你完成 Muse 登录，也不保存 Muse 账号密码。账号 Cookie 只保存在 `muse2api_data` 卷中。

### 自动导入 Cookie（文件夹 / Telegram）

Bot 可以直接把 Cookie 导入 Muse2API 账号池，不必手工打开管理面板。Bot 使用共享的 `MUSE2API_KEY` 调用 Muse2API 的管理接口，因此 Bot 与 Muse2API 的 Key 必须一致（Compose 默认已处理）。如果 Bot 连接外部 Muse2API，`MUSE_API_KEY` 必须是该实例的管理级 Key，否则无法写入账号池。

**文件夹导入**

- Compose 默认把宿主机的 `./cookie-inbox` 以只读方式挂载到 Bot 容器的 `/cookie-inbox`。
- 把 Cookie 保存为 `.txt` 或 `.json` 文件放进去。**文件名（去掉扩展名）就是账号标签**，建议重命名为易识别的名字（如 `muse-main.txt`）。
- Bot 启动时扫描一次；之后每 `COOKIE_SCAN_INTERVAL_SECONDS` 秒扫描一次（默认 60，设为 0 只扫描启动时）。放入文件后最多等待一个扫描周期；急用可私聊发送 `/cookies scan`。
- 同一个文件内容变化后会自动更新同一个账号；删除文件不会删除账号。
- 如果文件名带时间戳，想覆盖更新同一个账号时请固定文件名（例如始终使用 `muse-main.txt`）；不同文件名会被当成不同账号新增。
- 每个账号只放一个文件；不要同时放同名的 `.txt` 和 `.json`（例如 `main.txt` 与 `main.json`），它们会被当成两个不同标签。
- 要使用其他宿主机目录，在 `.env` 设置 `COOKIE_DIR_HOST`，例如：
  `COOKIE_DIR_HOST=D:/muse2api/cookie-inbox`
  （Windows 路径请用正斜杠；容器内路径固定为 `/cookie-inbox`）。
- 确保容器用户（uid `10001`）能读取该目录和文件；Linux 上通常需要目录 `755`、文件 `644`。
- 想立即扫描：私聊 Bot 发送 `/cookies scan`。

**通过 Telegram 导入**

- 在私聊中直接发送 `.txt` / `.json` 文件，或粘贴 Cookie 字符串。
- 文档默认用文件名（去掉扩展名）作为标签；可以在文件说明里写标签名。文件名带时间戳时，建议用说明写固定标签（如 `muse-main`），以便覆盖更新同一个账号。多个授权用户发送相同文件名时会更新同一个标签，建议用说明区分。
- 粘贴文本默认标签为 `tg-<你的 Telegram ID>`。
- 也支持第一行 `# label: 名称`，或批量行 `标签 | cookie`。
- 导入成功后默认删除含 Cookie 的 Telegram 消息（`COOKIE_DELETE_MESSAGE=true`），回复中只显示账号 ID、标签、Cookie 条数和状态，不显示 Cookie 值；不想删除可设为 `false`。
- Cookie 相关操作（包括 `/cookies` 命令）仅支持私聊，且只允许 `COOKIE_ADMIN_USER_IDS` 中的用户（未设置时，仅当 `ALLOWED_USER_IDS` 只有一个 ID 才授权此人）；群聊不会处理 Cookie。这样群成员可以使用 Bot，但看不到账号标签，也不能用同名标签覆盖已有账号。文件夹扫描不依赖 Telegram 白名单，`ALLOWED_USER_IDS` 为空时启动/定时扫描仍会导入。
- 同一个标签再次导入会更新已有账号，不会重复创建。若该账号之前因 Cookie 失效被自动停用，重新导入新 Cookie 会**自动重新启用**。

**Cookie 有效性自动实测与停用**

导入不等于 Cookie 还能用（只检查 `hatch_sess` 字段不能识别已过期会话）。开启 `COOKIE_TEST_ON_IMPORT=true`（默认）后：

- 新导入或通过 Telegram 更新的 Cookie 会在**后台串行实测真实登录会话**（打开 Chromium 验证，每个约 10–40 秒）。导入回复和 Bot 启动都**不会被测试阻塞**。
- 结果严格分三类：
  - **✅ 会话有效**：可正常使用，上游同步续签 Cookie；
  - **❌ 确认认证失效**：`COOKIE_DISABLE_INVALID=true`（默认）时**自动停用该账号**，避免生图/对话在兜底时继续调用死 Cookie；重发同名新 Cookie 会自动重新启用；
  - **⚠️ 未确认（网络/超时/代理异常）**：**绝不按失效处理**，也不会停用原本正常的账号。
- Telegram 发送或私聊 `/cookies scan` 导入完成后会在群里通知你实测结果；后台启动/定时文件夹扫描只写入容器日志并更新 `/cookies` 状态，不刷 Telegram 消息。
- 文件夹定时扫描对内容未变化的文件**不会重复实测**。
- 手动检测：Cookie 管理员私聊发送 `/cookies test`（测全部）或 `/cookies test 标签`（测指定账号），会实时显示进度。

**按钮二次确认清理 Cookie 账号**

以下清理操作都只在私聊、仅限 Cookie 管理员（`COOKIE_ADMIN_USER_IDS`），且必须点击按钮二次确认，绝不会一条命令直接删：

- `/cookies clear`：只列出**已确认失效**（`ok=False`，不含网络超时未确认）的账号，写明每个账号的**标签、完整账号 ID、Cookie 条数和状态**，底部带【✅ 确认删除】【❌ 取消】按钮。点确认才执行，单次确认令牌用完即失效，10 分钟自动过期。
- `/cookies del 标签或ID`（或直接发 `/cookies del` 从按钮选账号）：删除**指定**账号（不限于失效账号），同样弹出写明该账号详细信息的确认卡片。
- `/cookies` 状态列表：如果账号池里存在失效账号，底部会直接显示【🗑 清理全部失效 Cookie】和每个失效账号的单项删除按钮（全部都要再点一次确认）。
- `/cookies test` 测出失效账号后：结果消息底部会自动附上【🗑 清理本次失效的 Cookie】按钮，一键进入确认卡片（只针对本次测出失效的那些账号）。

删除规则：
- 只删除确认卡片里列出的账号，绝不错删同池里有效或未确认的账号；删除前会重新拉取账号池，已不存在的账号自动跳过。
- **不会删除宿主机 `cookie-inbox/` 里的源文件**。为防止 60 秒定时扫描把刚删掉的账号又加回来，已删文件会留下“已删除标记”：只要文件内容没变就不会自动重导；你更新文件里的 Cookie 或私聊重发新 Cookie 就会正常导入。

**Cookie 账号查重与去重（保留有效期最长）**

有时候同一个账号不小心导出/导入了两次（比如文件名叫 `main.txt` 又私聊发了一遍），会在账号池里变成两条记录，白占名额。

- 发送 `/cookies dup`（或点 `/cookies` 底部的【🔍 Cookie 查重（保留有效期最长）】按钮）。
- **判重依据**：比较 `hatch_sess`（30 天会话令牌）的**不可逆 SHA-256 短哈希**（由上游在 `/admin/accounts` 列表里提供 `sess_hash` 字段，接口仍然不返回原始 Cookie 明文，哈希也不能用来登录）。相同会话令牌才会归入同一组。
  - 为防误删，**仅凭浏览器设备 Cookie 相同不会自动合并**（同一浏览器先后登录两个不同 Muse 账号时可能共享设备标识）。如果是重新登录换了新 `hatch_sess` 的重复导出，需要你确认后通过 `/cookies del` 手动删。
- **保留规则**：每组保留 `sess_expires_at`（会话令牌有效期）最长的那条，未提供时按列表 `expires_at`；有效期一样时优先保留**已测试通过且已启用**的那条。
- **二次确认**：弹出确认卡片，逐组明确写出 **【✅ 保留：标签（ID: …，有效期至 …）】** 和 **【🗑 待删除：每条标签、完整 ID、有效期】**，只有点【✅ 确认删除】才执行；确认令牌只包含待删账号的 ID，且单次有效。被删的账号同样写入“已删除标记”，源文件未变化不会被定时扫描重新导入。

**查看状态**

- `/cookies` 查看 Cookie 文件夹、最近扫描结果和账号池；`/cookies scan` 立即扫描。
- 新导入账号的 `ok` 状态可能是“未测试”，生成时仍会尝试使用；如果失败，请到管理面板点击“测试”。
- 账号池里的 Cookie 仍然只保存在 `muse2api_data` 卷中；Bot 的 SQLite 只保存“来源 + 标签 + 账号 ID + Cookie 哈希”，不保存 Cookie 明文。

> 不要把 Cookie 文件提交到 Git；`cookie-inbox/` 已加入 `.gitignore` 和 `.dockerignore`。Cookie 等同于 muse.ai 登录凭证。

### 开始使用 Bot

1. 给 Bot 发 `/start`。
2. 发 `/id` 获取自己的 Telegram 数字 ID。
3. 将自己的 ID 填入 `.env` 的 `ALLOWED_USER_IDS`（如只想自己管 Cookie，也填入 `COOKIE_ADMIN_USER_IDS`），然后重建 Bot 容器：

```bash
docker compose up -d --force-recreate tg-bot
```

> 不要把多个 ID 写成 JSON 数组；使用逗号或空格分隔，例如 `123456789,987654321`。

4. 发送 `/start`，点击菜单或直接开始对话。
5. 如果还没有可用账号：把导出的 Cookie 文件放进 `cookie-inbox/`，或私聊发送给 Bot；用 `/cookies` 查看状态。

## 从旧 Bot 迁移

如果你原来使用 `zam1238/muse2api-tg-bot`，Compose 部署请按下表改名（旧变量名主要用于直接运行/自定义环境时兼容）：

| 旧变量 | 本项目 `.env` |
|---|---|
| `TG_TOKEN` | `TELEGRAM_BOT_TOKEN` |
| `ALLOWED_UID` | `ALLOWED_USER_IDS` |
| `MUSE_BASE`（仅使用外部 API 时） | `MUSE_API_BASE` |
| `MUSE_KEY` | `MUSE2API_KEY` |
| `TG_PROXY` | `TELEGRAM_PROXY` |
| `MAX_HISTORY` | `MAX_HISTORY_MESSAGES` |

原来的 `musebot` 终端菜单/Sing-box 安装流程不适用于容器化部署：Bot 用 `.env` 配置代理，Muse 账号代理在管理面板里配置，服务生命周期由 Docker Compose 管理。

## 功能与用法

### 命令

| 命令 | 说明 |
|---|---|
| `/start` / `/menu` | 打开主菜单 |
| `/help` | 完整使用说明 |
| `/img <描述>` | 生成图片，例如 `/img 橘猫晒太阳，水彩，竖屏` |
| `/vid <描述>` | 生成视频，例如 `/vid 镜头推进，海浪，10秒，9:16` |
| `/ask <问题>` | 普通提问；配合图片即为看图问答 |
| `/settings` | 调整图片/视频画幅、时长、参考视频模式 |
| `/jobs` | 查看当前聊天最近 10 个任务 |
| `/clear` | 清空当前聊天上下文（也可用 `/reset`） |
| `/system [设定]` | 查看/设置系统提示词；`/system reset` 恢复默认 |
| `/status` | 检查 Muse2API 健康状态、账号数量和 Bot 队列 |
| `/cookies` | 查看 Cookie 文件夹、扫描结果和账号池；`/cookies scan` 立即扫描 |
| `/cookies test [标签]` | 实测 Cookie 会话有效性（管理员私聊） |
| `/cookies clear` | 弹按钮二次确认后清理全部已确认失效的 Cookie |
| `/cookies del 标签或ID` | 弹按钮二次确认后删除指定 Cookie 账号 |
| `/cookies dup` | Cookie 查重，按钮二次确认后每组保留有效期最长的账号 |
| `/id` | 查看自己的 Telegram 用户 ID 和当前会话 ID |

### 对话

- 普通文字消息走 `muse-spark`，流式编辑回复。
- 每个聊天独立保存最近 40 条消息（可通过 `MAX_HISTORY_MESSAGES` 调整）。
- `/clear` 只清空上下文，不会删除设置和运行中的媒体任务。
- `/system` 设置每个聊天的系统提示词。
- 对话请求按聊天串行处理；上一条还在生成时，新消息会收到「还在生成」提示，避免把上下文写乱。

看图问答：

- 直接发送图片并写问题，Bot 会识别为对话；
- 或者明确发送图片并在说明里写 `/ask 这张图里有什么？`；
- 支持一个图片相册合并为一次问答；
- 当前轮的图片会以 data URL 发送给 Muse2API，下一轮不会再次发送历史图片（历史里只保存文字和「[附带 N 张图片]」标记）。

### 生成图片

- 异步任务接口：`POST /v1/images/tasks`，收到 202 后按进度轮询，不再依赖长连接等待生图。
- 每个图片任务带有稳定的 `Idempotency-Key`，Bot 进程在提交过程中重启时会用同一键安全重试。
- 默认模型：`muse-image-2.0`（与 `muse-image` 走上游同一通道）。
- 画幅：`1:1`、`4:3`、`3:4`、`16:9`、`9:16`。
- 描述中的「竖屏/手机壁纸/9:16」「横屏/宽屏/16:9」「4:3」「3:4」「正方形」等会覆盖当前设置。

示例：

```text
/img 一只穿着反重力宇航服的机械柴犬，电影级光影，16:9
手机壁纸，雪山日出，极简主义
```

### 生成视频

- 默认模型：`muse-video-2.0`（与 `muse-video` 同一通道）。
- 时长：4–30 秒，超过范围会收紧到边界。
- 画幅：`21:9`、`16:9`、`4:3`、`1:1`、`3:4`、`9:16`。
- 参考素材为一个图片时的图生视频、多个图片时的首帧/风格参考、参考视频的编辑/续拍、参考音频等由 Muse2API 处理。
- 提示词中可以使用官方引用写法：`@Image1`、`@Video1`、`@Audio1`。
- 上传参考视频时，设置面板中的「参考视频模式」可选：
  - **自动**：不传 `video_mode`，由上游理解；
  - **编辑**：传 `video_mode=edit`；
  - **续拍**：传 `video_mode=extend`。
- 描述中的「编辑/续拍/继续拍」也会覆盖设置（仅当本次附带参考视频时生效）。

示例：

```text
/vid 镜头缓缓推进，海浪拍打礁石，10秒，9:16
/vid @Image1 的主体在 @Image2 的场景中奔跑，20秒，21:9
```

### 发送参考素材

直接发送媒体即可，Bot 会自动下载并转为上游接受的数据：

- 支持图片：jpg、png、gif、webp、heic、heif、avif
- 视频：mp4、mov、webm、3gp（最长 120 秒，上游也会校验）
- 音频：mp3、wav、m4a、ogg、flac、aac、opus
- 文档：pdf、doc、docx
- 单次最多 10 个素材

行为约定：

- 不给说明的**图片**默认「优化并重绘」；
- 不给说明的**视频/音频**默认生成视频；
- 给图片配明显的问题（如「这是什么？」）会自动走看图问答；
- 明确要「编辑/生成图片」或 `/img` 时，走图片编辑/生成；
- 明确说「动起来 / 做成视频 / `/vid`」时，走视频；
- 私聊多个素材可组成相册，Bot 会等待约 0.9 秒再合并为一个任务；
- 群聊相册需要 `ALLOW_GROUP_CHATS=true` 且被 @ 或回复 Bot；Telegram 的隐私模式可能导致 Bot 收不到相册中的部分消息，见下文。

小技巧：

- 保持参考素材清晰，直接用「发送文件」而不是被 Telegram 强烈压缩的图片，画质更好。
- 图片编辑时，提示词尽量明确「保留什么、改变什么」。
- 参考视频较长时，提示词中说明用途，例如「按包装盒上的图案修改视频里的衣服，不要续拍」。

### 设置面板

`/settings` 会保存到 SQLite，按聊天独立保存：

- 图片默认画幅
- 视频默认画幅
- 视频默认时长
- 参考视频模式（自动/编辑/续拍）

设置只改默认值；描述里的显式提示优先。

### 任务队列与重启恢复

- 所有图片/视频任务保存在 SQLite 的 `jobs` 表；每个聊天会收到一条状态消息，完成后自动删除。
- 每个用户默认最多 2 个进行中或排队的媒体任务（`MAX_ACTIVE_JOBS_PER_USER`），全局最多 20 个活动媒体任务。
- 问答、看图、生图和视频共用 `MAX_CONCURRENT_TASKS` 个名额（默认 2）。排队的问答超过 `CHAT_QUEUE_TIMEOUT_SECONDS` 后会提示稍后再问，媒体任务则保留在 SQLite 队列中。
- 这些上限控制的是 Bot 侧追踪和发送，Muse2API 自身还有图片队列上限和并发上限。
- Bot 重启后：
  - `queued` 任务继续排队；
  - `processing` / `delivering` 任务恢复轮询/发送；
  - 正在提交的图片任务使用同一个 `Idempotency-Key` 重试；
  - 正在提交的视频任务**不会自动重试**，因为视频接口没有幂等键，重试可能重复消耗额度；任务会被标记失败并提示重新提交；
  - Muse2API 自己重启会把它未完成的内部任务标记失败，Bot 会把原因显示出来。
- 机器人不会自动取消 Muse 服务端已经开始的任务，也不会自动重新提交已失败任务。

### 队列与文件限制

Telegram Bot API（云端）限制：

- Bot 通过 `getFile` 下载 Reference：单文件最多 **20 MB**；
- Bot 上传：图片约 10 MB、视频/文档最多 **50 MB**；
- 超过 50 MB 的视频，Bot 会：
  - 如果配置了 `MUSE2API_PUBLIC_BASE`，发送可公开访问的媒体下载链接；
  - 否则提示到 Muse2API 管理面板媒体库下载。

可用 `MAX_UPLOAD_MB`、`REFERENCE_FILE_LIMIT_MB`、`MAX_REFERENCE_TOTAL_MB` 调整 Bot 侧限制（仍受上游 40 MiB/100 MiB 约束）。

需要大文件直传时，部署一个本地 Telegram Bot API Server，并设置：

```dotenv
TELEGRAM_API_BASE=http://telegram-bot-api:8081
TELEGRAM_LOCAL_MODE=true
```

此时 Bot 默认把 `MAX_UPLOAD_MB` 调整为 1900、参考素材单文件限制调整为 40 MB。本地 Bot API 服务本身不由本项目内置，需使用 `api_id` / `api_hash` 单独部署。

## 配置变量

`.env.example` 已按用途分组；常用项如下。

### Telegram 与 Bot

| 变量 | 默认 | 说明 |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | 必填 | BotFather 提供的 Token；也兼容旧名 `TG_TOKEN` |
| `ALLOWED_USER_IDS` | 空 | 私聊白名单，同时授权群管理命令；空表示私聊开放，不授予群管理权限 |
| `COOKIE_ADMIN_USER_IDS` | 空 | 私聊账号管理员；若配置了私聊白名单，管理员必须在其中。留空时仅兼容单人白名单，多人或无白名单则关闭 Telegram 账号管理 |
| `ALLOW_GROUP_CHATS` | `false` | 是否接收群/超级群的指令、@ 提及和回复 |
| `ALLOW_GROUP_IDS` | 空 | 指定开放给所有成员的群（负数 ID，逗号分隔），其他群不响应；留空时群内沿用私聊白名单 |
| `TELEGRAM_PROXY` | 空 | 访问 Telegram 的 HTTP/SOCKS 代理；兼容 `TG_PROXY` |
| `TELEGRAM_API_BASE` | `https://api.telegram.org` | 自建/本地 Bot API 地址 |
| `TELEGRAM_LOCAL_MODE` | `false` | 使用本地 Bot API 的大文件模式 |
| `TELEGRAM_DROP_PENDING_UPDATES` | `false` | 启动时是否丢弃离线消息；首次迁移时可设 true |
| `TELEGRAM_REQUEST_TIMEOUT_SECONDS` | `180` | Telegram 请求/上传超时 |
| `MAX_HISTORY_MESSAGES` | `40` | 每聊天保留的上下文消息数；兼容旧名 `MAX_HISTORY` |
| `AUTO_INTENT` | `true` | 是否从自然语言自动识别生图/生视频；关闭后只有 `/img`/`/vid` 会生成 |
| `LOG_LEVEL` | `INFO` | 日志级别 |

### Cookie 自动导入

| 变量 | 默认 | 说明 |
|---|---|---|
| `COOKIE_DIR_HOST` | `./cookie-inbox` | 宿主机上的 Cookie 文件夹；Compose 将其只读挂载到容器 `/cookie-inbox` |
| `COOKIE_DIR` | `cookie-inbox` | Bot 进程实际读取的目录；Compose 中固定为 `/cookie-inbox` |
| `COOKIE_SCAN_INTERVAL_SECONDS` | `60` | 定时扫描间隔（秒）；`0` 只在启动时扫描 |
| `COOKIE_DELETE_MESSAGE` | `true` | Telegram 导入成功后是否删除含 Cookie 的消息 |
| `COOKIE_MAX_FILE_KB` | `256` | 单个 Cookie 文件大小上限（KB） |
| `COOKIE_TEST_ON_IMPORT` | `true` | 新导入/更新的 Cookie 是否后台自动实测会话有效性 |
| `COOKIE_DISABLE_INVALID` | `true` | 确认认证失效的账号是否自动停用（重新导入新 Cookie 自动启用） |
| `COOKIE_TEST_TIMEOUT_SECONDS` | `180` | 单个账号实测会话超时（秒） |

### 队列与上游模型

| 变量 | 默认 | 说明 |
|---|---|---|
| `MAX_ACTIVE_JOBS_PER_USER` | `2` | 每用户同时活动媒体任务数 |
| `MAX_INFLIGHT_JOBS` | `2` | 全局同时处理的媒体任务数 |
| `MAX_CONCURRENT_TASKS` | `2` | 跨群和私聊的共享并发上限，包含问答、看图、生图、视频 |
| `CHAT_QUEUE_TIMEOUT_SECONDS` | `45` | 对话排队等待上限；超时提示稍后再问，不会堆积成长队列 |
| `MAX_TOTAL_ACTIVE_JOBS` | `20` | 全局活动任务上限 |
| `IMAGE_JOB_TIMEOUT_SECONDS` | `900` | Bot 等待图片任务的超时 |
| `VIDEO_JOB_TIMEOUT_SECONDS` | `3600` | Bot 等待视频任务的超时 |
| `IMAGE_POLL_INTERVAL_SECONDS` | `3` | 图片状态轮询间隔（秒） |
| `VIDEO_POLL_INTERVAL_SECONDS` | `5` | 视频状态轮询间隔（秒） |
| `STATUS_EDIT_INTERVAL_SECONDS` | `8` | 状态消息最小编辑间隔 |
| `JOB_RETENTION_DAYS` | `30` | 已结束任务记录的保留天数 |
| `MUSE_CHAT_MODEL` | `muse-spark` | 对话模型 |
| `MUSE_IMAGE_MODEL` | `muse-image-2.0` | 图片模型 |
| `MUSE_VIDEO_MODEL` | `muse-video-2.0` | 视频模型 |
| `MUSE_API_BASE` | `http://muse2api:10625/v1` | Bot 访问的 API 地址 |
| `MUSE_API_KEY` | 读取共享密钥 | 直接指定 Muse2API Key（Compose 默认传 `MUSE2API_KEY`） |
| `MUSE_API_KEY_FILE` | `/muse2api-data/muse2api.key` | 共享密钥文件路径 |
| `MUSE_PUBLIC_BASE` | 空 | 大文件下载链接的外部访问前缀；可由 `MUSE_PUBLIC_BASE` 或 `MUSE2API_PUBLIC_BASE` 提供 |

### Muse2API 服务

| 变量 | 默认 | 说明 |
|---|---|---|
| `MUSE2API_KEY` | 空 | 固定管理/API 密钥；空则自动生成并保存到数据卷 |
| `MUSE2API_BIND` | `127.0.0.1` | 管理面板在宿主机上的绑定地址 |
| `MUSE2API_HOST_PORT` | `10625` | 宿主机端口（默认映射 `10625:10625`） |
| `MUSE2API_PORT` | `10625` | 容器内监听端口；Bot 和健康检查会跟随此值 |
| `MUSE2API_PUBLIC_BASE` | 空 | 公开访问前缀，用于生成可访问媒体链接 |
| `MUSE2API_CONCURRENCY` | `2` | 上游最大并发任务数 |
| `MUSE2API_IMAGE_TIMEOUT` | `240` | 上游生图超时（秒） |
| `MUSE2API_VIDEO_TIMEOUT` | `600` | 上游视频超时基准（秒）；v1.6.20 起按时长分档（≤12s 至少 420s、13–20s 至少 600s、21–30s 至少 840s），此值大于 420 时取两者较大值 |
| `MUSE2API_FIRST_NAV_WAIT` | `12` | 首轮冷页面导航未就绪时自动重发 `Page.navigate` 的等待秒数（总等待仍受 `MUSE2API_LOGIN_WAIT` 限制） |
| `MUSE2API_CHAT_TIMEOUT` | `600` | 对话生成超时（秒），同时作用于内置 Muse2API 与 Bot 的 HTTP 等待 |
| `MUSE2API_DELIVERY_RETRIES` | `1` | 提示词未确认送达时的额外换号重试次数，优先换不同代理出口 |
| `GITHUB_PROXY_PREFIX` | 空 | 仅用于管理台版本检查的 GitHub 加速前缀；Compose 已禁用容器内一键升级，配置 `GITHUB_TOKEN` 时默认禁用前缀 |
| `GITHUB_UPDATE_PROXY` | 空 | 仅用于管理台版本检查的 HTTP/HTTPS/SOCKS5 代理 |
| `MUSE2API_GITHUB_TIMEOUT` | `12` | 管理台 GitHub 版本检查单次请求超时（秒） |

说明：Compose 传入 `MUSE2API_MANAGED_DEPLOYMENT=1`，容器内的“一键升级”已禁用，避免直接改容器内代码导致镜像与数据不一致。更新应使用 `git pull` + `docker compose up -d --build`。上面三个 GitHub 变量只影响管理台读取远端版本/更新信息，不会修改你的镜像或影响 Muse/Chromium 业务流量。

默认端口映射为 `127.0.0.1:10625:10625`。如需改端口，在 `.env` 中设置 `MUSE2API_HOST_PORT`（宿主机）和 `MUSE2API_PORT`（容器内）；例如两边都用 `18080` 时写 `18080:18080`。只改宿主机端口时，容器内保持 `10625` 即可。Compose 中 Bot 的 `MUSE_API_BASE` 会自动跟随 `MUSE2API_PORT`，健康检查也会使用该端口，不需要手工改。只有连接外部 Muse2API 时才需要单独设置 `MUSE_API_BASE`。

其余上游变量及其含义见 `vendor/muse2api/.env.example` 和 `vendor/muse2api/README.md`。

## 代理与网络

- **Telegram 网络**：设置 `TELEGRAM_PROXY`（HTTP/SOCKS5）。VLESS/Hysteria2 可先在宿主机或旁车运行 sing-box/Clash，再把 Bot 指向它暴露的 SOCKS5 端口。
- **Muse 账号网络**：在 Muse2API 管理面板中为每个账号配置独立 HTTP/SOCKS5 代理；这属于 Muse2API 本身能力，Bot 不参与。
- 本地 Bot API 与 Bot 的 `TELEGRAM_API_BASE` 也可以指向另一台容器/主机。
- **Docker Hub 无法访问**：可以在 `.env` 中为两个 Python 基础镜像指定镜像源，例如：

  ```dotenv
  BOT_PYTHON_BASE=docker.1ms.run/library/python:3.12-slim-bookworm
  MUSE2API_PYTHON_BASE=docker.1ms.run/library/python:3.11-slim-bookworm
  APT_MIRROR=https://mirrors.aliyun.com
  ```

  也可在宿主机配置 Docker daemon 的 `registry-mirrors`。镜像源可用性取决于你的网络，请替换为实际可访问的地址。`vendor/muse2api/Dockerfile` 增加了 `PYTHON_BASE`、`APT_MIRROR` 构建参数、apt 重试配置，并让 uvicorn 监听 `MUSE2API_PORT`（默认 18610，Compose 覆盖为 10625）。内置引擎基于正式版 **v1.6.20**，叠加了本项目的视频文本确认等待、页面气泡消失保护、多段对话检索停顿与思考间隙保护、链接与列表提取修复等补丁；同时保留上游的 8 MiB 参考图预压缩、多参考图弹窗取图隔离（#100）、单图 `[图1]`/`@Image1` 对照、直出免反问、视频公平选号与按 `weekly_reset` 冷却、异代理故障转移等新功能。

## 群聊使用

默认 `ALLOW_GROUP_CHATS=false`，只允许私聊，避免误触发和上下文混杂。

要让指定群的全体成员使用，同时只允许你自己私聊和管理账号，在 `.env` 中替换下面的示例 ID：

```dotenv
ALLOWED_USER_IDS=123456789
COOKIE_ADMIN_USER_IDS=123456789
ALLOW_GROUP_CHATS=true
ALLOW_GROUP_IDS=-1001234567890
MAX_CONCURRENT_TASKS=2
MAX_INFLIGHT_JOBS=2
CHAT_QUEUE_TIMEOUT_SECONDS=45
```

不知道群 ID 时，先填自己的用户 ID，开启群聊，暂时留空 `ALLOW_GROUP_IDS`，重建 Bot。由你在群内发送 `/id@你的Bot用户名`，把回复中的**当前会话 ID**（含负号）填入 `ALLOW_GROUP_IDS`。多个群用英文逗号分隔。每次改完配置执行 `docker compose up -d --build tg-bot`。

- 指定群的成员可以发送 `/ask 问题`、`/img 描述`、`/vid 描述`、@Bot 或回复 Bot，不必逐个添加用户。其他群不响应。未指定群时，群内沿用私聊白名单，已有部署不会因升级自动开放给全群。
- 群里的对话历史按**话题（Forum 话题 ID）+ 成员**分开保存：新建话题（旁聊）从空上下文开始，不会带上其他话题里的历史；同一话题内回复 Bot 或直接发文字会携带本话题最近上下文，管理员执行 `/clear` 清空当前话题历史。设置按“群 + 话题”共享。
- **`/ask 问题` 是独立单轮提问**：不携带任何历史或额外系统包装，发给 Muse 的就是问题原文，也不会把这次问答写进闲聊上下文。适合每次独立查新闻、查资料。群里的回复仍然全群可见。回复中的来源/超链接会保留为 `标题 (https://…)` 或 `[序号](https://…)` 的可点地址（自动解开 Muse 的跳转统计包装，直接显示真实的 GitHub/网页地址）；列表自动恢复 `1. 2. 3.` 编号并在每点之间空一行，长消息切分也不会把链接切断。
- 群管理命令和设置按钮只允许配置中明确授权的用户使用，并不读取 Telegram 群管理员身份。Cookie 管理只能由指定账号管理员私聊操作。不要在群里粘贴凭据。
- 私聊、群聊、看图、生图和视频**合计**最多同时执行 2 个任务。例如已有 1 个视频和 1 个问答时，第 3 个问题排队，默认 45 秒未开始就提示稍后再问。该时限不会中断已经开始的任务；媒体任务在 SQLite 中排队。`MAX_INFLIGHT_JOBS` 只能进一步限制媒体并发，不会增加共享名额。
- Telegram 隐私模式可能限制 @ 提及和相册的送达，优先使用 `/ask@你的Bot用户名 问题` 或回复 Bot。

## 安全建议

1. **设置 `ALLOWED_USER_IDS`**。空列表意味着任何拿到 Bot 用户名的人都可以在私聊里消耗你的 Muse 账号额度。
2. **把 Cookie 管理收紧到 `COOKIE_ADMIN_USER_IDS`**。这样群成员和普通用户可以使用 Bot，但看不到账号标签，也不能用同名标签覆盖你的 Cookie。
3. **保护 `.env` 和数据卷**。Bot 使用 Muse2API 的管理级 Key；拿到它等于拿到管理面板权限。
4. **不要把 `?key=` 放进浏览器地址栏**。管理面板请直接打开 `/admin` 再粘贴 Key。
5. 管理面板默认只绑定 `127.0.0.1`；确需公网暴露时，务必加 HTTPS 反向代理和访问控制。
6. `.env.example` 中的 `MUSE2API_KEY` 会被 Compose 显式传入。若使用管理面板的自动生成密钥，Bot 重启时会重新读取；轮换密钥后需要重启 Bot 才能生效。
7. 若需要对外提供 API 给其他用户，建议使用 Muse2API 上游推荐的前置网关方案，为下游发放独立前置 Key，不要把本管理 Key 交给第三方。
8. 生产环境建议设置 `DOCKER-USER`/防火墙规则，只让反向代理访问 10625（或你自定义的 `MUSE2API_HOST_PORT`）。
9. **保护 Cookie 文件夹和 Telegram 消息**。`cookie-inbox/` 只读挂载并默认不进入 Git；导入成功的 Cookie 消息默认删除（`COOKIE_DELETE_MESSAGE=true`），但发送后仍可能留在 Telegram 服务器或对方设备上，请只在私聊中使用。

## 更新

### 更新 Bot 自身

```bash
git pull --ff-only
docker compose up -d --build tg-bot
```

Bot 数据保存在 `bot_data` 卷，重建镜像不会丢失 SQLite 和进行中的任务记录。Cookie 文件保存在宿主机的 `cookie-inbox/`（或 `COOKIE_DIR_HOST`），已导入的账号保存在 `muse2api_data` 卷，重建 Bot 容器不会删除。

### 更新内置 Muse2API

当前仓库固定内置正式版 v1.6.20（不含上游未发版的 main 分支改动）。要同步到新的上游**正式版标签**：

```bash
bash scripts/update-upstream.sh v1.6.21
```

`scripts/update-upstream.sh` 会读取本地当前版本号，下载原版旧标签与目标标签压缩包，对每个文件做**三方合并（git merge-file）**：本项目加的端口、视频等待、对话流与链接排版补丁会自动保留；若上游与本地改动发生无法自动合并的冲突，脚本会**中止且不修改** `vendor/muse2api`。脚本只依赖 bash、curl、tar 和 git。

合并后请先跑测试再重建：

```bash
pytest -q
python vendor/muse2api/tests/test_video_late_attachment.py
python vendor/muse2api/tests/test_chat_turn_stream.py
docker compose up -d --build
```

不要直接用上游原版文件覆盖 `vendor/muse2api`（会丢失本地补丁导致端口 18610、视频误判或对话截断等问题复发）。Compose 中设置了 `MUSE2API_MANAGED_DEPLOYMENT=1`，管理面板不会尝试在容器内自更新；升级应在宿主机通过重建镜像完成。

### 备份与恢复

数据卷名称通常为 `muse2api-tg-bot_muse2api_data` 和 `muse2api-tg-bot_bot_data`。升级前建议备份：

> 注意：`docker compose down -v` 会删除这两个卷，包括 Muse 账号、自动生成的 API Key、机器人上下文和未完成任务记录。不要把它当作普通重启命令。

```bash
docker compose stop
docker run --rm \
  -v muse2api-tg-bot_muse2api_data:/data \
  -v muse2api-tg-bot_bot_data:/botdata \
  -v "$PWD":/backup \
  alpine sh -c "tar czf /backup/muse2api-backup-$(date +%F).tgz -C /data . -C /botdata ."
docker compose start
```

恢复时用对应卷挂载解压，并先做好空卷验证。不要把原始 Cookie、Key 或备份文件提交到 Git。

## 常见问题

**`TELEGRAM_BOT_TOKEN` 无效或 Bot 起不来**
查看 `docker compose logs tg-bot`。确认 `.env` 没有多余空格，Token 是 BotFather 给的完整字符串，且没有在别处同时运行同一个 Bot 的轮询实例（Telegram 会报 409 Conflict）。

**Muse2API 鉴权失败**
确认 Bot 使用的 Key 与 `Muse2API` 容器一致。如果使用自动生成密钥，执行 `docker compose exec muse2api cat /app/data/muse2api.key`；如果使用 `.env` 固定值，重建 Bot 让环境变量生效。

**没有可用账号/生成失败**
先看 `/cookies` 确认账号已导入；再到管理面板点击账号的测试，确认 Chromium 已启动、账号未过期、视频额度未耗尽。`/status` 可查看启用账号数量。

**Cookie 文件夹没有自动导入**
确认 `.env` 的 `COOKIE_DIR_HOST` 指向正确目录，文件是 `.txt` / `.json` / `.cookie`，且文件名不是隐藏文件。执行 `docker compose logs tg-bot | Select-String Cookie`（或 `grep Cookie`）查看扫描日志；私聊发送 `/cookies` 和 `/cookies scan` 查看文件数、解析错误和账号池。注意 Bot 只读取顶层文件，删除文件不会删除账号。

**发送 Cookie 提示“只支持私聊”或“未授权”**
Cookie 导入只允许在私聊中由 `COOKIE_ADMIN_USER_IDS` 里的用户操作（未设置时，仅当 `ALLOWED_USER_IDS` 只有一个 ID 才授权此人）。先在 `.env` 设置你的 Telegram 数字 ID，重建 Bot；不要在群里发送 Cookie。如果只把别人加入 `ALLOWED_USER_IDS`，他们可以使用 Bot，但不会获得 Cookie 导入权限。

**Cookie 导入后仍无法生成**
Cookie 可能已过期或缺少 `hatch_sess`。重新从浏览器导出全部 Cookie（至少包含 `hatch_sess`），覆盖 `cookie-inbox/` 里的同名文件，或再次私聊发送。到管理面板点击账号“测试”；`/cookies` 会显示 `核心齐全`、`已测试通过/未测试` 和是否“已禁用”。如果显示“已禁用”，请在管理面板启用该账号。

**视频文件太大无法上传**
默认云端 Bot API 上限 50 MB。配置 `MUSE2API_PUBLIC_BASE` 获取下载链接，或部署本地 Telegram Bot API Server 并设置 `TELEGRAM_LOCAL_MODE=true`。参考素材单文件默认限制 20 MB，可通过变量提高，但云端 getFile 仍受 20 MB 限制。

**群聊发消息没反应**
确认 `ALLOW_GROUP_CHATS=true`，且消息是命令、回复 Bot 或 @Bot。若设置了 `ALLOW_GROUP_IDS`，群 ID 必须在里面（超级群是负数，可用 `/id` 查看）。若 Bot 开启隐私模式，普通消息不会被 Telegram 送达。

**群成员提示“该命令仅管理员可用”**
`/system`、`/settings`、`/clear`、`/jobs`、`/status` 和设置/任务菜单在群里只允许 `ALLOWED_USER_IDS` 或 `COOKIE_ADMIN_USER_IDS` 中明确列出的用户操作。管理员在群内打开的菜单或查询结果仍然全群可见。

**任务状态停在处理中**
先看 `/status` 和 `docker compose logs -f muse2api`。上游任务记录和 Bot 状态在重启后都会保留；Bot 重启恢复。若 Muse2API 重启，它自己的未完成内部任务会被标记失败，Bot 会显示错误。

**生成头像/多候选图片时提示“模型未生成媒体，仅返回文本”**
Muse 的对话模型有时会把头像请求当成“设置账号头像”，返回多个候选并询问选择，而不是直接给一张图片附件。Bot 已为图片任务附加“只生成并直接返回一张图片，不要生成多个候选”的输出要求。若仍然出现，请查看 Muse2API 数据卷中的调试文件，把 `atts`、`buttons`、`agentHtml` 的结构（可脱敏图片 URL）发给维护者；不要发送 Cookie：

```bash
docker compose exec muse2api ls -lt /app/data/debug-*.json
docker compose cp muse2api:/app/data/debug-text-only.json ./debug-text-only.json
```

**图片/视频任务重复消耗额度吗**
Bot 通过异步任务接口创建任务后只轮询，不会在轮询时重复提交。图片提交带幂等键；视频在提交阶段重启时选择不自动重试，避免重复消耗额度。

**助手回复“我来查一下…”后没有下文，或长回复重复两遍**
内置 Muse2API 已做多段对话与检索停顿适配：每次对话开启独立网页线程（历史由 Bot 随消息一并发送，避免网页旧会话与历史重复叠加）；遇到后台搜索/工具停顿不再按 0.6 秒静默断流；助手只回开场白且后续一直无产出时会报“未产出后续回答”而不是把开场白当成最终回复；草稿气泡被替换重写时通过 SSE 快照帧（`snapshot: true`）让 Bot 整段替换占位消息，不会把两份正文拼在一起。若使用外部 Muse2API 而不是本仓库内置容器，需要同步更新外部服务。

**视频生成很慢**
内置 Muse2API 收到“收到，16:9 横屏、6 秒，小猫钓鱼 — 直接生成。”或其他普通回复后会继续等本次视频，不再因为文字静止约 10 秒就判定失败。文字和封面都不算成片。明确失败、额度不足、服务故障或需要用户确认等情况仍会单独处理。

- `MUSE2API_VIDEO_TIMEOUT` 控制生成等待时间（默认 600 秒）。经常超过 10 分钟时可改为 `1200`。`VIDEO_JOB_TIMEOUT_SECONDS` 控制 Bot 轮询上限（默认 3600 秒，需留出排队时间）。这两个超时不应与文字误判混为一谈。
- 等正在执行的任务结束后更新代码，运行 `docker compose up -d --build`。只重建 Bot 不会更新内置 Muse2API。用 `docker compose exec -T muse2api grep -n 'def _video_text_is_terminal' /app/engine.py` 核对运行中的引擎。外接 API 需要单独更新。
- 已失败的任务不会自动补发，请先到 Muse 查看成片，避免重复消耗额度。

## 开发与测试

需要 Python 3.11+（Docker 镜像使用 3.12）：

```bash
python -m venv .venv
. .venv/bin/activate  # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt -r vendor/muse2api/requirements.txt
pytest -q
ruff check .
python vendor/muse2api/tests/test_video_late_attachment.py
```

测试不访问真实 Telegram 或 Muse。Bot 使用模拟请求和临时 SQLite；视频等待测试用模拟时钟验证延迟出片、超时和明确失败。

项目结构：

```text
muse2api_bot/
  app.py            # 启动、轮询、健康检查与生命周期
  config.py         # 环境变量配置
  db.py             # SQLite 设置/历史/任务/Cookie 导入记录
  muse_client.py    # Muse2API 异步客户端（含 SSE 与下载）
  jobs.py           # 持久化队列、恢复、轮询和发送
  chat_service.py   # 流式对话
  intent.py         # 命令/自然语言路由与提示词参数提示
  media.py          # 参考素材分类、下载与 data URL
  cookie_import.py  # Cookie 解析、文件夹扫描、幂等导入与账号更新
  handlers/         # Telegram 命令、菜单、媒体、Cookie 和文本处理器
  keyboards.py      # 内联按钮
  submission.py     # 任务确认与提交辅助
tests/              # 单元测试
cookie-inbox/       # 本地 Cookie 投放目录（Compose 只读挂载；默认已忽略）
vendor/muse2api/    # 内置 Muse2API v1.6.20（MIT）
scripts/            # 一键部署、上游同步
docker-compose.yml  # 一键启动 API + Bot
Dockerfile          # Bot 镜像
entrypoint.sh       # 读取共享密钥并降权运行
```

## 已知边界

- 只支持 Telegram Bot 的长轮询，一个 Bot Token 同时只能运行一个 Bot 实例。
- 内置 Muse2API 升级时，上游 `engine.py` 的视频等待/回复判定若有变化，需要重新核对随本项目维护的本地补丁；不要把上游文件直接覆盖成未适配版本。
- 不支持在 Bot 内取消 Muse 服务端任务；目前只支持查看任务状态和限制任务数。
- 群聊对话历史按群和成员分开，画幅、系统提示词、任务列表按群共享；在群里发送的内容仍对其他群员可见。
- 所有成员共享全局并发上限（问答和媒体合计默认 2 个），不保证每人各有一个名额；实际并发还受上游账号和服务限制。
- 图片问答的图片附件不会写入后续对话历史；后续追问若要继续引用图片，需要重新发送。
- 视频上传受 Telegram 云端 Bot API 的 50 MB 限制；需要更大文件请使用本地 Bot API。
- 不提供计费、配额、按用户隔离的 API Key 或 Webhook 管理。
- Cookie 文件夹只扫描顶层的 `.txt` / `.json` / `.cookie` 文件；删除文件不会自动删除已导入的账号。
- 升级上游 Muse2API 后，API 可能存在破坏性变化；请审阅后再构建。

## 许可与致谢

- 本项目代码使用 MIT License，见 [LICENSE](LICENSE)。
- 内置的 [Muse2API](https://github.com/czg86389-hub/muse2api) 为 MIT 许可，许可证保留在 `vendor/muse2api/LICENSE`。
- 功能设计参考了 [zam1238/muse2api-tg-bot](https://github.com/zam1238/muse2api-tg-bot)（MIT）。
- 详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

Muse2API 仅用于技术交流与自动化运维研究，请遵守 muse.ai/Meta 的服务条款及所在地法律法规。账号 Cookie、API Key 和生成的媒体都由部署者自行保管。
