# frs —— 免费脱敏堆栈

<p align="center">
  <img src="assets/frs.svg" width="160" alt="frs 标志">
</p>

[English](README.md) | [Русский](README_RU.md) | [中文](README_ZH.md)

对于 GitHub 分享卡片，请在仓库“设置”→“常规”→“社交预览”中上传 `assets/frs-social-preview.png`。

用于本地免费模型访问堆栈的一键式安装程序/管理器：
一个带故障转移的清洗型 carrier 代理、两个卫星桥接，以及
针对每个模型的智能评分和工具调用评分。

在 Linux 和 Windows 上原生运行；Windows 路径已在真实的 Windows 11 机器上
进行了端到端验证（安装、分阶段更新、重启
后仍保持状态）。macOS 将在后续版本中获得一个专用脚本，并且
WSL2 会原样运行 Linux 路径（发行版内的 systemd，已通过
桥接测试）。

## 通俗来说，这是什么

许多人工智能服务商提供优质模型的免费使用权限，但每一家
都要求用户拥有独立的账户、独立的API密钥和独立的端点，而且
每次请求都会向他们透露你的身份以及你所使用的设备信息。

frs 将这一切简化为一件事：在你自己的
计算机上运行一个小型服务，该服务提供一个与 OpenAI 兼容的 URL。 只需让任何工具
调用该服务，你就能获得整套免费模型，这些模型会自动
被发现，并附有真实标签（包括每个模型所需的上下文量、
对工具的处理能力），当某个提供商
宕机或对你实施速率限制时，系统会自动进行故障转移。

故障转移具有上下文感知性：备用方案绝不会为你的会话提供
比初始模型更小的窗口。返回临时错误的提供程序
有一次重试机会，之后请求将转至
状态正常的通道。 历史记录中大型工具的输出结果会被折叠为
简短的摘要（最新输出仍保留完整内容）——在一次实际测试中，
这将一个 115 KB 的请求压缩至 6.7 KB。而且重启堆栈绝不会
截断仍在写入中的响应。

在任何数据离开你的机器之前，内置代理都会对其进行清理。
你的用户名、主目录路径、主机名、内核、IP 地址
以及 Git 身份都会被确定性地替换为占位符，
因此上游缓存仍可正常工作。 存在两条特殊通道：一条以匿名方式连接
OpenCode 的免费层，另一条则通过
真实的 Google 会话驱动 Gemini 的 Web 界面。后者明确不属于私有通道，frs
在所有地方都将其标记为非私有。

简而言之：免费模型、单个端点、包含故障转移功能，你的机器
数据将保存在本地。

## 安装

    curl -fsSL https://frs.cache-node.online | sh

Windows（PowerShell）：

    irm frs.cache-node.online | iex

该链接会根据客户端提供相应的启动程序：curl 会获取 bash
脚本，PowerShell 会获取 Windows 安装程序（Carrier 与
Gemini 桥接器原生支持；OpenCode 桥接器在 WSL2 下运行，
其中 TLS 网关已通过验证）。

Windows 安装程序无需管理员权限。它会在标准位置探测 Python
3.11+，将运行环境部署到
`%USERPROFILE%\.redact-proxy`，注册两个在登录时
运行的计划任务（即“carrier”和“Gemini bridge”），并从旧环境（若存在）中
导入密钥。 重新运行这一行命令即为
更新路径：首先运行回归测试，并将旧版本
保留在 `.prev` 中以备回滚。

可通过管道传递的选项：

- `--components carrier,opencode,gsb`（卫星组件隐含 carrier）
- `--clean` 首先检测并清除现有堆栈。标准
  env、状态、测量账本和 gsb 账户将通过
  备份予以保留，且在干净
  安装后，账本会自动恢复。
- `--agents hermes` 通过
  仅追加标记块集成代理的 dotenv。代理自身的密钥绝不被触及，
  且在 frs 首次访问该文件前会对其进行备份。
- `--dry-run` 仅打印计划，不进行任何操作。

如果不带任何参数运行 `frs`，则会打开交互式菜单。

已在 Debian 13 和 Fedora 43（全栈，systemd）上进行测试，也在 Alpine
3.20 和 Arch 容器上（纯净环境：所有缺失的先决条件，
从 curl 到 systemd，均会显示具体错误信息而不会
导致崩溃），以及在 Windows 11 24H2 上（安装、门控更新、
重启后状态保留、98 个模型的列表）。

## 你将获得什么

    Hermes/任意 OpenAI 客户端 ─▶ redact-proxy :8130   按模型 ID 清洗并路由
         ├── /opencode   ─▶ opencode-free-bridge :20129（匿名，按 IP 识别）
         ├── /gemini-web ─▶ gemini-stealth-bridge :20133（携带真实身份）
         └── /<api-lane> ─▶ 直连免费 API（密钥在 ~/.config/frs/.env）

将任何兼容 OpenAI 的客户端指向 `http://127.0.0.1:8130/v1`。
模型集群：17条通道中约有110个模型（OpenRouter、Kilo、NVIDIA
NIM、OVHcloud——无需密钥，无需账户——Cerebras、Groq、Gemini API、
FreeInference等）。模型ID的显示格式为
`glm-5.3-flash [freeinf] 1M AG-75`：通道标签、
简短形式的报告上下文、可选的评分后缀。每个上下文数值都带有其
来源信息——通过探测测得、从提供商处获取、
手动固定，或采用保守的下限值——因此你始终能分辨哪些数值
是声明值，哪些是实测值。

## 命令

    frs info                  使用指南 + 警告
    frs install [--clean]     安装组件 + 代理集成
    frs status                单元、环境、集成
    frs health                端点检查 + 按通道冒烟测试
    frs keys list|add|remove  规范 env 密钥管理
    frs keys import [FILE]    导入密钥：无参数 = 扫描常见 env
                              位置（仅限 API 形态的键）；带 FILE = 全部
    frs cookie                gemini-web 会话：自动流程
                              （捕获续期/设置、临时桥接扩展、
                              Downloads 导出、浏览器数据库、gsb 登录）。
                              frs cookie --manual 是引导式兜底，
                              等待你输入正确内容
    frs modify --port N       更改 carrier 端口
    frs agentic [--lane L]    AG：自测工具调用探针
    frs aa --refresh          II：Artificial Analysis 指数拉取
    frs adopt                 登记已有的手动部署
    frs reinstall             卸载（保留状态）+ 安装
    frs uninstall [--purge-keys]
    frs check                 可更新性：carrier / opencode 桥 / gsb
                              与上游对比，以提交为准（绝不用标签或
                              时间）；6 小时定时器在偏差时通知
    frs update                对策略为 “auto” 的组件应用更新
                              （默认：仅 carrier）——门控安装，含
                              编译 + 回归门控与回滚；两个桥默认
                              仅通知，因为都带本地增量（门控过滤、
                              固定版本）。按组件在
                              ~/.config/frs/update-policy.json 切换
    frs update --force        无论新旧，从 origin 重新铺设 carrier
                              （修复路径）；其余组件仍按各自策略

### Windows 管理

    python %USERPROFILE%\.redact-proxy\frsman.py status
                              任务、端点、含上下文来源的模型列表
                              （与 frs status 同一模式）
    python %USERPROFILE%\.redact-proxy\frsman.py health
    python %USERPROFILE%\.redact-proxy\frsman.py check --json
                              可更新性：origin 提交与已安装
                              印记对比（按组件）
    python %USERPROFILE%\.redact-proxy\frsman.py update --force
    python %USERPROFILE%\.redact-proxy\frsman.py uninstall

一个通知任务每小时检查一次上游，并在组件发生漂移时
触发一个 Windows 通知（当会话为无头模式时，
由标记文件传递该消息）。重新运行安装的一行命令始终
是安全的：检查机制和回滚机制会保护每次替换操作。

## 分数

- **AG** 是一项自测的工具调用探针（4 项检查：选择、
  参数保真、克制、结果采纳），经 carrier 运行，
  因此精度按通道计：会剥离 `tools` 的网关得分为
  `tools_supported: false`，不显示数值。
- **II** 是 Artificial Analysis 智能指数，在
  配置了 `AA_API_KEY` 时，每次刷新都会获取该值。根据 AA 的条款，
  必须进行归因，没有匹配结果的通道将不显示任何内容。

这两项采用不同的测量方法，因此无法进行比较。

## 环境策略

规范键位于 `~/.config/frs/.env` (0600) 中。 分布：
为登录 shell 生成了 `env.sh`/`env.fish` 个片段，并在每个代理的 dotenv 中添加了一个
仅追加块（代理密钥优先，而 frs
块仅包含该代理缺失的密钥）。 carrier 直接读取
规范文件（`REDACT_DOTENV`）。

## 现状与路线图

整体已设计完成，细节仍在打磨。按落地顺序：

- **macOS 安装程序**：一个专用的 `frs-mac.sh`（三个
  用户单元的 launchd 等价物）。基础架构：`deploy/PLATFORMS.md`
  矩阵，其调度模式已在 mark-dawn 安装程序
  系列中得到验证。
- **AA 智能指数 (`II-`) 通道**：代码已就绪，但受
  API 密钥限制；目前 Artificial Analysis 仅向 Pro 订阅用户
  提供模型列表（检测到 403 错误）。这取决于
  上游的访问权限，而非我们这边。
- **hermes 之外的代理集成**：仅追加的 dotenv 块
  模式可扩展至任何代理目录。目前仅 `hermes` 已接入。
- **v1.0 标签**：已打上标签。`FRS_REF=v1.0.0` 固定了经过审计的 Linux
  版本；平台安装程序将以 v1.1+ 落地，不会移动
  这个固定点。

## 警告

- `gemini-web` 通道具有 **身份标识**：Google 会看到该通道上的每个
  提示词。请仅将你会在 Gemini 网页端粘贴的内容路由至此通道。
- 出站环境决定通道判定：基于 IP 的允许规则、基于 IP 的
  令牌过滤、地理位置屏蔽。新服务器上的 403/401 状态码先按出站问题处理，
  除非证实另有原因。
- opencode 通道与你的 **出站 IP** 相关联：在 VPN/隧道
  主机上，`opencode.ai` 必须绕过隧道（采用 DIRECT 路由，在
  通配规则之前），否则该许可将失效。 `frs health` 会通过
  差异化验证（opencode.ai 跟踪记录与通用跟踪记录的对比）来确认这一点。
- 免费通道随时可能变化，且不会提前通知——请以 `frs health` 的结果为准。
- opencode 桥接器带有一层内嵌覆盖（网关过滤修复与
  声明的上下文暴露），上游基底已固定。其三道
  门控（bun 测试、TLS 指纹、gate-drill）必须通过。

## 仓库布局

    install.sh   引导脚本：从固定引用获取 frs CLI 并执行
    frs          CLI 本体（上述全部命令 + 交互式菜单）
    stack/       运行时源码：carrier 代理、模板、冒烟测试、
                 排序回归、AG 探针、AA 拉取、管理脚本、
                 桥接覆盖层（内嵌修复、MANIFEST 固定）
    deploy/      旧部署路径 + Windows 参考脚本

## 致谢与传承

这个栈并非凭空出现：

- **[kirijin/the-pool](https://github.com/kirijin/the-pool)**: carrier（`redact-proxy`）、
  部署手册、Windows 验证和各项技能都在这里
  诞生并成熟（2026年12 月）。 frs 是同一套
  技术栈的打包安装版；carrier 的 AGPL-3
  许可证由此继承而来。
- **[azrinaldi/opencode-free-bridge](https://github.com/azrinaldi/opencode-free-bridge)**
  (MIT)，即 OpenCode 免费层桥接器。frs 在其之上提供了一个本地覆盖层：
  包含网关过滤器修复以及声明的上下文窗口
  暴露（上游均不具备）。该覆盖层的基准提交
  固定在 `stack/opencode-bridge-overlay/MANIFEST.md`。
- **[azrinaldi/gemini-stealth-bridge](https://github.com/azrinaldi/gemini-stealth-bridge)**
  (MIT)，即 frs 安装和管理的 Gemini Web 桥接二进制文件。
- **[Artificial Analysis](https://artificialanalysis.ai/)**: 是
  “智能指数”（`II-`）评分的来源。其方法论与其
  条款适用，需注明出处。
- Cookie-Editor 以及
  *Export-cookie-JSON-for-Puppeteer* 扩展模式：为 gemini-web 通道提供数据的
  Cookie 导入路径。
- 由 **[Hermes Agent](https://github.com/NousResearch/hermes-agent)**
  (Nous Research) 构建并维护：本仓库中的每次审计、测试和修复均
  由其在人工指导下执行。

## 许可协议

AGPL-3，继承自 the-pool——本栈的诞生地。
内嵌的桥接覆盖层与 gsb 二进制文件为 MIT（沿用其上游）。
