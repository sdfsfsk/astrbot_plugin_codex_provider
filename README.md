# astrbot_plugin_codex_provider

[AstrBot](https://github.com/AstrBotDevs/AstrBot) 插件：将 **OpenAI Codex（ChatGPT 订阅）** 作为模型服务提供商接入 AstrBot，使用 ChatGPT 订阅额度调用 Codex 后端，无需 OpenAI Platform API Key。

推荐使用插件内置的 **`/codex_login` 登录**：管理员在私聊中发起授权，插件自动保存凭据并续期，**无需安装 Codex CLI，也无需手动复制 Access Token**。同时保留手动填入 Access Token 的可选接入方式。

> 参考实现：[dsh-codex](https://github.com/Yan-Zero/dsh-codex)（DeepSeek Harness 的 Codex 插件）。

## 功能

- **安全 OAuth 登录**：管理员私聊执行 `/codex_login`，凭据写入 AstrBot 插件数据目录并自动续期；也兼容手动 Access Token
- **代理支持**：默认 `http://127.0.0.1:10808`（v2rayN 混合端口），可改为 Clash（`7890`）等任意 HTTP/SOCKS 代理，留空则直连；模型请求与订阅查询均走代理
- **实时模型发现**。WebUI 每次点击「获取模型列表」时，插件会读取官方 Codex CLI 最新稳定版本，再用当前登录账号请求 Codex 的模型目录。也可以在插件配置里固定客户端版本。
- **订阅查询**。管理员用 `/codex_usage` 查看当前 Codex 账号的额度、可用重置权益，以及插件记录的模型 Token、美元估算和缓存命中率。
- **图片生成、编辑与 GIF**：`/codex_image` 指令 + LLM 工具 `codex_generate_image`，自动发现最新图片模型（含 GPT Image 2.6），也可固定模型；附加或引用图片时走编辑端点，支持最多 5 张参考图。GIF 优先使用原生输出，未开放时可通过分镜合成
- **联网搜索**：LLM 工具 `codex_web_search` 调用 Codex 自带搜索（`alpha/search`），支持实时/索引/缓存三种模式；插件配置可一键强制禁用 AstrBot 自带联网
- **推理深度可调**：插件配置下拉框或 `/codex_reasoning` 指令，五档可选
- **1.5 倍速模式**：插件配置或 `/codex_fast` 指令开关 priority 服务层级
- **完整能力**：流式输出、工具调用（Function Calling）、推理内容回放（`reasoning.encrypted_content`）、多模态图片输入
- **过期提醒**：启动时自动检测令牌有效期并在日志中提醒

## 风险提示

使用 ChatGPT 订阅（Plus/Pro）的 Codex 额度驱动聊天机器人**可能违反 OpenAI 服务条款**，OpenAI 官方对非编码场景使用 Codex 订阅有封号风险。AstrBot 官方也曾因此顾虑撤回过相关 PR（见 [AstrBotDevs/AstrBot#7991](https://github.com/AstrBotDevs/AstrBot/issues/7991)）。**请自行评估风险，建议使用小号。**

## 安装

1. 将本插件目录放入 AstrBot 插件目录 `data/plugins/`，或在 WebUI 插件页通过仓库链接安装；
2. 重启 AstrBot；
3. 打开 WebUI → **服务提供商** → **新增提供商** → 选择 **OpenAI Codex 订阅**，Key 栏留空并保存；
4. 使用 AstrBot 管理员账号在私聊中发送 `/codex_login`，按提示完成浏览器授权，插件会自动填入令牌。

## 登录方式

> 注意：auth.openai.com 在部分地区无法直连，**登录全过程建议挂代理**（如 v2rayN、Clash）。

### 方式一：`/codex_login` 指令登录（推荐，无需 Codex CLI）

请使用 AstrBot 管理员账号在**私聊**中发送，群聊会拒绝展示设备码：

```
/codex_login
```

机器人会回复一个设备码登录链接和验证码，在浏览器打开链接（挂代理）、登录 ChatGPT 账号并输入验证码即可。登录成功后插件会：

- 将刷新令牌保存到 `data/plugin_data/astrbot_plugin_codex_provider/codex_auth.json` 的受保护凭据库；为兼容 AstrBot WebUI，会把短期 Access Token 自动填入空 Key 或旧 OAuth 来源；
- 通过不可逆 token 指纹跟踪 OAuth 轮换历史，仅更新/移除插件管理的旧令牌副本，手工多账号 Key 保持不变；**令牌到期自动续期**，可用 `/codex_logout` 安全退出。

> 说明：采用设备码授权流程，不需要本地回调端口（Windows 上 Codex 默认回调端口可能落在系统保留段内导致无法监听），手机浏览器也能完成授权。

### 方式二：手动粘贴 Codex CLI 令牌（可选）

仅在选择手动管理令牌时使用此方式；已通过插件内置 `/codex_login` 登录的用户可跳过本节。

1. 安装并登录官方 Codex CLI：
   ```bash
   npm install -g @openai/codex
   codex login
   ```
2. 登录完成后，打开凭证文件：
   - Linux/macOS：`~/.codex/auth.json`
   - Windows：`C:\Users\<用户名>\.codex\auth.json`
3. 复制其中的 `access_token`（一个很长的 JWT，以 `eyJ` 开头），粘贴到提供商配置的 **Key** 栏；
4. 保存并启用。手动粘贴的令牌有过期时间，过期后重新获取粘贴，或改用 `/codex_login`（支持自动续期）。

## 配置说明

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `key` | 空 | 推荐留空并使用 `/codex_login`，成功后会自动填入短期 Access Token；也可手动填写 `eyJ` 开头的令牌，手工多账号 Key 不会被 OAuth 登录覆盖 |
| `api_base` | `https://chatgpt.com/backend-api/codex` | OAuth 安全边界，固定为该官方 HTTPS 地址；需要代理时请配置 `proxy` |
| `proxy` | `http://127.0.0.1:10808` | 代理地址。v2rayN 混合端口默认 `10808`（旧版 HTTP 端口为 `10809`），Clash 默认 `7890`，支持 `http://` / `socks5://`，留空直连 |
| `model` | `gpt-5.6-sol` | 对话模型。可在 WebUI 获取当前账号的模型列表后选择 |
| `timeout` | `120` | 请求超时（秒） |
| `custom_extra_body` | `{}` | 自定义请求体扩展参数，必须受所选模型和 Codex 后端支持，一般无需修改 |

> 手动填写 Key 时，请粘贴 **`access_token` 本体**（`eyJ` 开头的长 JWT），不要填 `account_id`、`refresh_token` 等其他字段。使用插件内置 `/codex_login` 时，Key 由插件自动填入。

### 插件配置（WebUI → 插件管理 → OpenAI Codex 订阅接入 → 插件配置）

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `usage_period` | `30d` | 模型用量的统计与保留范围。`today` 为 AstrBot 时区的今天，`7d` 和 `30d` 为滚动近 7 天和近 30 天 |
| `client_version` | `auto` | Codex 客户端版本。自动模式在获取模型列表时查询官方 npm 包的最新稳定版。填写 `0.170.0` 等 `x.y.z` 版本号可手动固定，填回 `auto` 恢复自动模式 |
| `reasoning_effort` | `medium` | Codex 推理深度（下拉框选择），也可用 `/codex_reasoning` 指令调整 |
| `fast_mode` | 关 | 1.5 倍速模式（priority 服务层级），也可用 `/codex_fast` 指令开关 |
| `enable_search_tool` | 开 | 注册 `codex_web_search` LLM 联网搜索工具 |
| `force_codex_web_search` | 关 | 开启后自动禁用 AstrBot 自带联网搜索（`provider_settings.web_search`），关闭时自动恢复原值 |
| `search_mode` | `live` | 搜索模式：live 实时抓取 / indexed 仅索引 / cached 仅缓存 |
| `search_context_size` | `medium` | 搜索结果规模：low / medium / high |
| `image_model` | `auto` | 在线获取最新图片模型；也可填写具体 `gpt-image-` 模型 ID，或用 `/codex_image_model` 查看、切换、刷新 |
| `image_quality` | `auto` | 图片输出质量，与自动选模独立；改图追求画风一致建议锁 `high` |
| `gif_frames` | `9` | GIF 帧数，2～36；2～16 帧优先请求原生输出，可用 `/codex_gif_frames` 修改 |
| `gif_fps` | `10` | GIF 目标播放帧率，1～30 FPS |

### 推理深度（reasoning_effort）

在**插件配置**下拉框选择，或用指令 `/codex_reasoning <级别>` 即时切换（自动保存）：

| 取值 | 说明 |
|------|------|
| `minimal` | 最少推理（最快） |
| `low` | 低 |
| `medium` | 中（默认） |
| `high` | 高 |
| `xhigh` | 最高（最慢，额度消耗大） |

各模型支持的档位不同。[GPT-6.1 Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol) 和 [GPT-6 Astra](https://developers.openai.com/api/docs/models/gpt-6-astra) 不支持 `minimal`；本插件会将 `minimal` 转成 `low`，默认 `medium` 可保持不变。

### 1.5 倍速模式（fast_mode）

在**插件配置**开启，或用指令 `/codex_fast on` / `/codex_fast off` 即时开关（自动保存）。开启后以 `priority` 服务层级请求，响应速度约提升 1.5 倍，但订阅额度消耗也更快。

## 命令

| 命令 | 说明 |
|------|------|
| `/codex_login` | 管理员私聊设备码登录，凭据进入受保护存储并自动续期 |
| `/codex_logout` | 管理员删除 OAuth 凭据及其旧配置副本，保留其他手工 Key |
| `/codex_usage` | 管理员查询当前 Codex 账号的额度、重置权益和该账号经插件产生的模型用量 |
| `/codex_reasoning [级别]` | 管理员查看或设置推理深度（minimal/low/medium/high/xhigh） |
| `/codex_fast [on/off]` | 管理员查看或开关 1.5 倍速模式 |
| `/codex_image_model [auto / 模型ID / list / refresh]` | 管理员查看、选择或刷新图片模型；设置自动保存，与插件配置共用 |
| `/codex_image <描述>` | 生成或编辑图片；包含 GIF/动图等描述时生成 GIF（最多 5 张参考图） |
| `/codex_gif_frames [帧数] [FPS]` | 管理员查看或保存 GIF 帧数与播放帧率，默认 9 帧、10 FPS |

另注册 LLM 工具 `codex_generate_image` 与 `codex_web_search`，LLM 可在对话中自主调用生成图片、编辑当前或引用消息中的图片、联网搜索。`codex_generate_image` 默认使用消息内参考图；仅当用户明确要求忽略附图并从零生成时，才传入 `use_reference_images=false`。

### 自动发现与选择图片模型

默认 `image_model=auto`。插件在线读取 [OpenAI 官方模型目录](https://developers.openai.com/api/docs/models)，提取图片模型链接，按数字版本选择最新一代；同版本保留官方目录排列顺序。例如 `2.10` 排在 `2.5` 前面，不会按字符串误排序。日期快照和对话模型不会进入自动选择。

官方目录是公开模型信息，不是当前 Codex 账号的授权列表。Codex 的普通「获取模型列表」用于对话模型，不能用它判断图片模型是否开放。图片模型最终能否调用，以账号向 Codex 图片接口发起请求的结果为准；不会因为生成失败而悄悄换用其他模型。

管理员可使用以下指令，模型设置会立即生效并保存到插件配置：

| 指令 | 行为 |
|------|------|
| `/codex_image_model` | 查看当前设置、自动模式选择、候选模型和目录来源 |
| `/codex_image_model list` | 查看图片模型候选列表 |
| `/codex_image_model refresh` | 立即重新获取官方目录，明确提示刷新成功及模型数量，或刷新失败及备用来源；不改变手动选模设置 |
| `/codex_image_model auto` | 使用自动模式，跟随官方目录中的最新一代 |
| `/codex_image_model gpt-image-2.6-sunburst` | 固定使用 2.6 Sunburst |
| `/codex_image_model gpt-image-2.6-flare` | 固定使用 2.6 Flare |
| `/codex_image_model gpt-image-2` | 手动选择旧版 Image 2 |

- 官方目录缓存 6 小时，到期后在下次自动选模或查询时刷新；并发请求共用一次查询。访问目录使用提供商配置的代理，不发送 OAuth 凭据，也不跟随重定向。
- 获取失败时使用进程内上次成功目录；尚无成功目录时使用内置备用目录（优先 Images 2.6，保留 2.5 和 Image 2）。查询指令和日志会明确提示失败，5 分钟后下次调用重试；`refresh` 可立即重试。重载插件会清除目录缓存。
- 手动模型允许填写未来的 `gpt-image-` 模型 ID，不必等插件添加下拉选项；手动模式生成图片时不访问模型目录。模型是否受支持仍由上游校验。
- `image_quality` 与 `image_model` 独立；升级保留原质量设置。文生图与改图共用选模设置，进度提示显示实际请求的模型名。

### GIF 动图：优先使用原生输出（v1.8.0）

发送 `/codex_image 让角色眨眼，生成循环 GIF`，也可以附图或引用带图消息。命令描述包含 `GIF`、`动图`、`动态表情`或`动起来`时会请求 GIF；LLM 工具也可显式设置 `animated=true`。普通图片生成和编辑仍返回 PNG。

OpenAI 的 [Images 2.6 发布说明](https://openai.com/index/introducing-images-2-6/)、[文生图 API](https://developers.openai.com/api/reference/resources/images/methods/generate)和[编辑 API](https://developers.openai.com/api/reference/resources/images/methods/edit)已公开 GIF 输出。插件沿用现有 Codex 订阅端点，根据 [Codex 源码](https://github.com/openai/codex/blob/main/codex-rs/codex-api/src/images.rs)发送顶层字段 `output_format: "gif"`、`frame_count` 和 `frame_duration_ms`，不需要额外 API Key。公开 API 支持不代表订阅账号已获 GIF 预览权限；实际以 Codex 上游响应为准。

- `gif_frames`：默认 **9**，范围 **2～36**。**2～16 帧**优先请求原生 GIF，校验为多帧后直接发送原始文件；如果上游以 HTTP 400 明确拒绝 GIF（例如 `GIF output is not enabled for this request.`），才用原模型发一次分镜请求。**17～36 帧**直接生成分镜，不截断用户设置。
- `gif_fps`：默认 **10 FPS**，范围 **1～30**。原生 GIF 将帧间隔取整到最接近的 10 毫秒；分镜合成也以 10 毫秒为单位近似。管理员用 `/codex_gif_frames` 查看，或用 `/codex_gif_frames 16 10` 保存帧数和帧率。
- 分镜模式用 Pillow 切片并合成循环 GIF，无需 FFmpeg；同一张分镜中格子越多，每格分辨率越低，单帧最长边限制为 512 像素。重复帧可能合并，但会保留累计播放时长。
- 内容审核拒绝、鉴权失败、限流、超时、其他上游错误或无效图片不会触发第二次生成。插件不把普通 PNG 或单帧 GIF 当成原生动图发送。

### 图片编辑说明

- 消息中有可读取的当前图片或引用图片时，命令和 LLM 工具都会调用 `/images/edits`；没有参考图时才调用 `/images/generations`。
- 如果消息带图但全部读取失败，插件会取消任务并明确报错，不再静默降级为文生图。
- `gpt-image-2` 会自动以高保真方式处理参考图，不支持额外设置 `input_fidelity`；`image_quality=high` 提升输出质量，但不等于锁定未编辑区域的像素。
- ChatGPT 网页版还可能使用未公开的提示改写、资产状态或区域编辑编排，当前 Codex 订阅端点不能保证与网页结果逐像素一致；若必须保证遮罩外像素完全不变，需要另行实现遮罩或局部区域合成流程。

### v1.6.3 AstrBot 4.29 会话参数兼容

- 修复 AstrBot 4.29 消息链路传入 `conversation_id` 时，插件 `_query_stream()` 抛出 `unexpected keyword argument 'conversation_id'`，导致普通回复和流式回复全部失败的问题。
- 接收会话参数并按框架约定传递为 `x-astrbot-conversation-id` 请求头；不会把它混入 Responses 请求体或 Codex 服务端会话字段。账号请求头和按 session_id 计算的缓存标识继续保留。
- 回归测试通过真实框架的公开对话入口，覆盖普通/流式回复以及有/无会话 ID。升级后重载插件或重启 AstrBot，无需更换模型或重新登录。

### v1.6.2 GPT-6.1 Sol 与新模型发现修复

- 模型查询参数和 User-Agent 共用的 `CODEX_CLIENT_VERSION` 更新为 `0.162.0`。旧版 `0.153.4` 可能返回 HTTP 200 和部分旧模型，但隐藏 `gpt-6.1-sol`、`gpt-6-sol`、`gpt-6-luna`。
- 提供商初始化时统一使用插件当前的 User-Agent 和 originator，避免 WebUI 保存的旧请求头覆盖新版本；其他自定义请求头继续保留，无需手动修改已保存的提供商配置。
- 内置备用目录补充这三个模型；在线返回的其他模型继续按原始 ID 合并并去重，无需逐个添加到代码。在线获取失败或尚未登录时也能显示备用选项。
- 升级后重载插件或重启 AstrBot，在 Codex 服务提供商点击「获取模型列表」，选择 `gpt-6.1-sol` 等模型并保存。模型 ID 和账号开放范围以 [OpenAI 官方模型说明](https://learn.chatgpt.com/docs/models)及实际接口返回为准，备用目录不代表账号授权。

### v1.6.1 图片目录刷新提示

- `/codex_image_model refresh` 在线获取成功后，明确显示“图片生成模型刷新成功”、本次获取的模型数量和自动模式当前选择。
- 在线刷新失败时明确提示使用的是上次成功目录还是内置备用目录，不会把缓存回退显示为刷新成功。

### v1.6.0 图片模型自动发现与选择

- 移除生成请求和提示文案中的固定 `gpt-image-2`，默认在线发现最新图片模型。
- 新增插件配置 `image_model` 和管理员指令 `/codex_image_model`，支持自动模式、手动固定、候选查询及强制刷新。
- 增加目录缓存、并发合并、获取失败提示和重试间隔；保留原来的质量配置、参考图处理和 PNG 校验。
- 升级后重载插件或重启 AstrBot，再发送 `/codex_image_model` 检查当前模型；旧配置未设置 `image_model` 时默认使用 `auto`。

### v1.5.3 GPT-6 模型发现修复

- 模型查询参数和 User-Agent 共用 `CODEX_CLIENT_VERSION`，当时更新为 `0.153.4`，修复旧版本 `0.50.0` 请求返回 HTTP 200 但模型数组为空的问题。
- 内置备用目录新增 `gpt-6-astra`；在线目录仍会合并服务端向当前账号开放的模型，并自动去重。模型出现在列表中不代表账号一定具备调用权限。
- 在线获取遇到 HTTP 错误、网络异常或无效响应时保留备用目录，并记录警告；异常诊断会经过凭据脱敏。
- 升级后重载本插件或重启 AstrBot，再到 Codex 服务提供商点击「获取模型列表」，选择 `gpt-6-astra` 并保存。

### v1.5.2 图片错误诊断

- 图片接口返回结构化错误时，插件会显示经过长度限制和凭据脱敏的 `error.message` / `error.code`，不再只显示 HTTP 400。
- OpenAI 安全系统拒绝会转换为明确中文原因并保留 request ID，便于调整提示词、参考图或向官方排查；非 JSON 与未知响应体仍不会直接回显。

### v1.5 安全与协议加固

- OAuth Bearer 只能发送到固定的 `https://chatgpt.com/backend-api/codex`，拒绝自定义主机、HTTP、userinfo、非标准端口和查询参数。
- 凭据采用严格版本格式、跨进程文件锁、随机临时文件、flush/fsync 与原子替换；Windows 使用当前用户 DPAPI 加密，POSIX 文件权限限制为 `0600`。
- 多模型实例共享刷新协调器，锁内核对 access token 与账号，防止 refresh token 轮换竞争或跨账号串用。
- 支持 `response.done`、嵌套 SSE error、流关闭、截断响应拒绝、terminal quota 不重试，以及会话 prompt cache key。
- LLM 工具 schema 现在声明必填参数、`additionalProperties=false` 和参考图默认值；搜索引用会转换成可点击 URL。
- 插件禁用或卸载时会取消登录轮询、恢复 AstrBot 搜索、终止 Codex provider 实例并注销 provider 类型，重新启用时自动恢复。
- 图片输入、输出、提示词和搜索词均有边界限制；生成图片写入 AstrBot managed temp，由框架统一清理。

> 运行边界：一个 `ASTRBOT_ROOT` 只应由一个 AstrBot 进程使用。文件锁与 CAS 可防止跨进程旧响应覆盖 login/logout，但 OAuth 网络刷新 single-flight 只在单进程内保证；多开实例请使用各自独立的数据根目录。

`/codex_usage` 输出示例：

```markdown
## Codex 订阅用量 · plus
- 主要窗口（5 小时） · 剩 88% · 06-15 18:30 重置
- 次要窗口（7 天） · 剩 66% · 06-18 09:00 重置
- 重置卡 1 张 · 可用 0 张 · 最早 12-26 13:49 到期

**模型用量 · 近 30 天**

- gpt-6.2-sol · 12,000 Token · 入 11,000 / 出 1,000 · 缓存命中 18.2% · 约 $0.0282
```

QQ 官方机器人使用原生 Markdown。额度和重置信息来自当前账号的接口返回。模型用量依据本插件收到的 Codex 对话响应，按账号保存到插件数据目录的 `codex_usage.sqlite3`。插件启动、配置保存重载时及运行期间每小时，都会按所选范围删除超期的用量记录。缩短范围会清理旧记录，之后调长也无法恢复。升级前没有时间戳的记录会按升级时间开始计算保留期限，日期报表从新记录开始统计。

缓存命中率使用上游实际提供的缓存计数。美元按查询时的 OpenAI 标准短上下文 API 报价估算。没有报价、缺少计数和没有用过的模型会省略。[QQ Markdown 文档](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/type/markdown.html) [OpenAI API 价格](https://developers.openai.com/api/docs/pricing)

## 实现原理

- 通过 AstrBot 的 `register_provider_adapter` 注册 `codex_chat_completion` 提供商类型，插件加载后即出现在 WebUI 提供商列表；
- 复用 AstrBot 内置 Responses API 提供商的消息转换 / 工具调用 / 响应解析逻辑，仅叠加 Codex 后端要求：
  - 端点 `POST {api_base}/responses`，强制 SSE 流式（`store: false`，非流式入口自动聚合）；
  - 请求头 `Authorization: Bearer <token>`、`chatgpt-account-id`（从令牌 JWT 解析）、`originator: codex_cli_rs`、`OpenAI-Beta: responses=experimental`；
  - 请求体补全 `instructions`、角色规范化（`system` → `developer`）、消息体类型化（`input_text` / `output_text`）；
  - Codex 后端的终止事件可能是 `response.completed` 或 `response.done`，插件从 `response.output_item.done` 收集完整输出项并重建最终响应；
- 推理深度 / 倍速模式为插件级配置，每次请求时注入 `reasoning.effort` 与 `service_tier`；
- 模型发现走 `GET {api_base}/models`。查询参数 `client_version` 和 User-Agent 使用同一个版本号。自动模式下若 npm 暂不可用，插件会沿用上次获取的版本或初始兼容版本，继续请求 Codex 在线目录。列表按服务端顺序显示可选模型。
- 订阅查询走 `GET /backend-api/wham/usage` 和 `GET /backend-api/wham/rate-limit-reset-credits`，通过配置的代理和同一账号令牌读取。[OpenCodex 重置卡查询](https://github.com/lidge-jun/opencodex/blob/dev/src/codex/auth-api/reset-credit-service.ts)
- 图片生成走 `{api_base}/images/generations`（纯生成）与 `{api_base}/images/edits`（带参考图），模型由插件配置 `image_model` 决定；`auto` 从公开官方模型目录解析图片模型，手动模型直接透传；
- 联网搜索走 `{api_base}/alpha/search`，即 Codex 客户端内置的独立搜索协议。

## 故障排查

| 现象 | 排查 |
|------|------|
| 图片模型没有自动更新 | 发送 `/codex_image_model` 确认设置为 `auto`，再用 `/codex_image_model refresh` 立即刷新；若显示备用目录或旧缓存，检查目录获取失败提示和代理 |
| 图片模型出现在候选列表但无法生成 | 公开目录不代表账号授权；查看图片接口返回的错误，确认模型 ID、订阅权限和质量设置；可手动选择已验证可用的模型 |
| 获取模型列表时缺少新模型 | 确认「Codex 客户端版本」为 `auto` 或填了支持该模型的版本号，保存后重新获取列表。可选模型也受登录账号和工作区开放范围影响 |
| 回复时报 `unexpected keyword argument 'conversation_id'` | AstrBot 4.29 的会话参数与旧插件不兼容；升级至 v1.6.3 或更新版本并重载插件，无需更换模型或重新登录 |
| 在线模型获取失败 | WebUI 会显示 HTTP 状态码或错误类型。检查 Codex 登录状态与代理后重试 |
| 测试连接失败（连接错误/超时） | 检查代理端口是否真实监听：`netstat -ano \| findstr 1080`。v2rayN 7.x 混合端口是 `10808`，旧版 HTTP 端口是 `10809`，Clash 是 `7890`；填错端口会全部请求失败 |
| 测试连接失败（「Key 不是有效的访问令牌」） | Key 栏误填了 `account_id` 等字段，请粘贴 `eyJ` 开头的 `access_token` 本体 |
| 401/403 | 检查令牌状态和账号权限；使用内置登录时，由管理员私聊发送 `/codex_login` 重新授权。仅手动管理 CLI 令牌的用户需要重新 `codex login` 并更新 Key |
| 「no usable output」（v1.1.0 前） | Codex 后端 completed 事件 output 为空所致，v1.1.0 已修复，请升级插件 |

## 开发验证

测试需要 AstrBot 源码环境以及 `pytest`、`pytest-asyncio`。回归覆盖 OAuth、Responses SSE、工具 schema、模型发现、图片生成与编辑，以及原生 GIF、分镜回退和 OneBot 动图发送：

```powershell
$env:PYTHONPATH = "H:\\path\\to\\AstrBot"
python -m pytest -p no:cacheprovider -q tests
```

## 许可证

[AGPL-3.0](LICENSE)
