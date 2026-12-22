# frs — 免费脱敏堆栈

<p align="center">
  <img src="assets/frs.svg" width="160" alt="frs 标志">
</p>

[English](README.md) | [Русский](README_RU.md) | [中文](README_ZH.md)

免费的 AI 模型分散在十几个提供商那里，每个都要求独立的账户、密钥
和端点——而且每次请求都会泄露你的身份。frs 是你自己电脑上一个
支持 OpenAI 协议的小型服务：将任何工具指向它，便能获得一支自动
发现、真实标注的免费模型大军，故障转移**绝不会**收窄你会话的
上下文窗口。代理会将用户名、主目录路径、主机名和 Git 身份信息
替换为稳定的占位符——上游缓存功能持续正常运行。

原生支持 Linux、Windows 和 macOS；WSL2 会原样运行 Linux 路径。

## 安装

Linux 和 macOS：

    curl -fsSL frs.cache-node.online | sh

一个链接，两个系统——Linux 获取 systemd 堆栈，macOS 获取
launchd（**无论哪种情况都不需要管理员权限**）。安装固定到最新审核
过的标签，而非 `main`：被入侵的 `main` 推送不会安装任何东西。
`FRS_REF=main` 跟踪开发分支。

Windows（PowerShell）：

    irm frs.cache-node.online | iex

> [!IMPORTANT]
> 安装完成后，客户端的提供方列表中会出现一个名为 **Free-Redacted** 的
> 自定义提供方——要使用 frs，请从它的模型列表中选择。关于「免费」的
> 一点说明：OpenCode 免费通道和 OVH 无密钥通道开箱即用；其余每条通道
> 都需要密钥——这些是你在各家提供商处自行注册的免费套餐：每条通道
> 一个环境变量，任何地方都无需付费，但 frs 不附带任何人的密钥。

> [!CAUTION]
> `gemini-web` 通道携带你的真实身份：Google 能看到经由它发送的每一条
> 提示。只发送你愿意粘贴进 Gemini 网页版的内容。

该链接会检测客户端环境：curl 会获取 bash 引导程序，PowerShell
会获取 Windows 安装程序。

> [!TIP]
> 重新运行同一条单行命令就是更新：先跑回归门控，旧版本会保留
> 以便回滚。

Linux/macOS 安装程序中的有用参数：`--components
carrier,opencode,gsb`、`--clean`、`--agents hermes`、`--dry-run`。

## 你将获得什么

    Hermes/任意 OpenAI 客户端 ─▶ redact-proxy :8130   按模型 ID 清洗并路由
         ├── /opencode   ─▶ opencode-free-bridge :20129（匿名，按 IP 识别；Linux）
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133（携带真实身份）
         └── /<api-lane> ─▶ 直连免费 API（密钥在 ~/.config/frs/.env）

17 条通道约 110 个模型——OpenRouter、Kilo、NVIDIA NIM、
OVHcloud（无需密钥，无需账户）、Cerebras、Groq、Gemini API、
FreeInference等。模型ID包含其来源信息：
`glm-5.3-flash [freeinf] 1M AG-75` — 运行通道、简短的上下文描述
（通过探测测量、从提供商处获取、手动固定，
或采用保守的下限值），以及可选的工具调用评分。 历史记录中
大型工具的输出将折叠为一个摘要（最新条目仍保持
完整）——某次经过测量的会话从 **115 KB 缩减至 6.7 KB**。而且重启
堆栈时，绝不会截断仍在写入中的答案。当可用性比模型身份更重要时，
列表中还有跳转器——`256K-hopper`、`1M-hopper`、`loose-hopper`——
它们会在所有合适的通道之间跳转。

`/v1/models` 的每一行还带有聊天级别的**可用性**判定——`ok`、`dead`
或 `unknown`——以及 `last_checked` 时间戳。探测程序按轮转节奏向每
个模型自己的通道发送一个小预算补全请求（上限 16 token——部分通道
强制要求这一最小值；每个通道每轮只探测一个模型，以免耗尽免费通道
的配额）。节奏自适应：当某个位置持续失败时，复查间隔会加倍，并且
遵守通道的 `Retry-After`。`200` = ok，明确的 `404/410` =
dead，其余临时性错误（`429`/`5xx`/网络）= unknown——限流绝不是对模
型的判决。连续两个 dead 判定会把该位置从列表和故障转移池中移除；
之后一次存活的应答会把它恢复。位置绝不会无声消失——移除会记入日
志，`availability` 字段就是你的选择器在挑选之前看到的东西。当通道
报告 token 用量时，代理会把它记入审计日志，并按天按通道汇总到
`token_ledger.json`——仅作计量，绝不用于限制请求。发布了数据政策
的通道，其行还会带有 `may_train_on_prompts`。发送 `X-FRS-Privacy: 1`
即可让故障转移链只保留政策声明不训练的通道——失败即关闭：未发布
政策的通道会被排除，没有不训练提供商的请求会收到命名的 502。

<details>
<summary><strong>支持的客户端</strong>——安装器会自动注册到检测到的
每个客户端；<code>frs agents scan</code> 显示实时矩阵</summary>

自动注册（写入配置、先备份、经校验）：

| 客户端 | 写入位置 |
|---|---|
| Hermes Agent | `~/.hermes/config.yaml` 提供方条目（不切换你的当前模型） |
| OpenCode | `opencode.json` 提供方 + 模型映射 |
| pi | `models.json` 提供方条目 |
| Jan | `config.toml` 提供方条目 |
| LibreChat | `librechat.yaml` 端点 |
| dsh (DeepSeek Harness) | `settings.yaml` 提供方条目 |
| Continue | `config.yaml` 模型条目 |
| 一切读取 `OPENAI_BASE_URL` 的工具 | 仅环境变量导出 |

引导式（UI 或状态库管理——你填两个字段，我们打印具体是哪些）：
Zed（JSONC——带注释的配置我们绝不重写）、Cline、Roo Code、Cursor、
Windsurf、OpenHands、LM Studio、Cherry Studio、Msty、AnythingLLM、
Kilo Code。

不兼容（协议格式问题，而非配置）：Codex CLI（仅 Responses API）、
Claude Code（Anthropic 协议）、Gemini CLI（Google 协议）。

</details>

注册带标记、幂等且经校验——`frs uninstall` 会移除它写入的每一个
代码块。

## 配套小部件

[quwi](https://github.com/[NAME]/quwi) —— 面向 KDE Plasma、Quickshell、
Waybar、GNOME Shell 和 Noctalia 的配额小部件——直接在桌面面板上显示
frs 所用各服务商的剩余配额。

    curl -fsSL quwi.cache-node.online | sh

## 命令

    frs status | health          单元与集成；按通道冒烟测试
    frs stats [--follow]         审计窗口摘要；--follow 实时跟随
    frs keys list|import         规范 env 密钥 (~/.config/frs/.env, 0600)
    frs cookie [--manual]        gemini-web 会话捕获
    frs check                    可更新性：以提交为准（绝不用标签）
    frs update [--force]         门控安装，带回滚
    frs uninstall                完全卸载：代理、单元、目录；密钥先备份
    frs agentic                  工具调用探针

Windows：同一表面位于堆栈文件夹中的 `frsman.py` 位置
（status、health、check --json、update --force、uninstall）。macOS：当某个组件
发生漂移时（无头模式下为标记文件），
通知器每 6 小时触发一次原生通知。

## 统计与日志

`frs stats` 打印审计窗口的摘要：请求数、状态、failover 深度、脱敏计数、压缩节省、令牌用量和通道可用性。carrier 在 512 KB 时轮转账本，因此摘要会标明窗口范围，绝不冒充终生总量。`frs stats --follow` 实时跟随账本，并交错显示 carrier 的 journald 事件。审计行不含内容——只有计数、大小和哈希。菜单选项 12 打开同一摘要。

## 警告

> [!WARNING]
> `curl | sh` 会以你的用户权限运行本仓库中的代码。获取走的是到
> github.com 的 TLS 连接，安装固定到**已签名标签**并用 gpg 校验签名
> （首次安装时记录签名密钥指纹——后续获取会拒绝其他密钥），门控在
> 任何内容激活前运行——但这就是信任模型，直白地写在这里。例外声明：
> Windows 安装器（`frs-win.ps1`）不校验标签签名——原生 Windows 没有
> gpg（TLS + gsb 的 SHA256）。Windows 上的 `frsman update` 同样是
> 命名跳过。Linux 和 macOS 在安装和更新时都校验签名。

> [!NOTE]
> `opencode` 桥接器仅在 Linux 上原生运行——其 TLS 门控会拒绝
> Windows 和 macOS（已实测），因此这些系统上该通道不存在。
> 在 VPN/隧道主机上，opencode.ai 必须绕过隧道，否则通道失效。

- 通道判定由出站环境决定：新机器上的 `403/401` 先按出站问题处理，
  除非证实另有原因。免费通道随时可能变化——请以 `frs health`
  的结果为准。

## 仓库布局

    install.sh   初始化：获取代码库，分发 Linux/macOS
    frs 命令行工具（Linux）
    stack/ carrier、模板、冒烟测试、网关、探针、覆盖层
    deploy/ 平台安装程序（frs-win.ps1、frs-mac.sh）+ 部署方案

<details>
<summary><strong>致谢与传承</strong> — frs 借鉴、适配与构建的对象</summary>

**传承**

carrier 和部署手册来自
[the-pool](https://github.com/[NAME]/the-pool)。

**桥接器**

OpenCode 桥接器是
[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)
(MIT)，带有一层内嵌覆盖——包含网关修复和声明的上下文暴露功能，
而上游版本均不具备。Gemini 桥接器是
[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)
(MIT)。

**隐私与脱敏技术**

脱敏器的设计借鉴了开放隐私工程生态，借鉴对象一一列明：

- **Microsoft Presidio** —— 带编号的假名（`[IP-1]`、`[UUID-2]`：
  按值稳定的标识符，使不同实体保持可区分）遵循 Presidio 的
  伪名化设计；"先匿名化、后还原"的算子配对是客户端 map
  端点的设计原型。"以构造代替检测"的立场同样源于此。
- **secrets-patterns-db**
  ([mazen160/secrets-patterns-db](https://github.com/mazen160/secrets-patterns-db))
  —— `stack/templates/key_shapes.json` 背后的凭据形态目录：
  1600+ 条经 ReDoS 测试、带置信度标注的正则，经 curated 前缀
  门控筛选导入。CC BY-SA 4.0；源自 Trufflehog 的子集为 AGPL，
  与 frs 的 AGPL-3 兼容。
- **LiteLLM guardrails** —— 按类别划分脱敏范围（实体类别按
  profile 切换、pre-call/post-call 模式）的模型，即脱敏
  profile 设计所遵循的范式。
- **金丝雀标记** —— `frs health` 中的泄漏检测金丝雀借鉴了
  canary-token 实践；Dragos 2026 年的研究（约 200 万条携带
  金丝雀的提示词）将其在 AI 服务上规模化验证。

**上下文精简**

上下文精简层由我们自行构建，灵感来自
[RTK](https://github.com/rtk-ai/rtk) 系列的令牌精简工具。

**构建工具**

由 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 在
人工指导下构建和维护。

</details>

## 许可协议

AGPL-3，源自 the-pool。内嵌的 bridge 覆盖层和
gsb 二进制文件采用 MIT 许可证（其上游项目亦如此）。
