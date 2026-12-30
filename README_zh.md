# web-forager

**礼貌地读取公开网络，把一份已经按“不可信内容”筛过的记录交给智能体。**

**保证：** 工具或 CLI 动作交回的每个第三方字符串都按操作员的门策略过筛；
该门会扣留的正文不会写进原始缓存。同一份 268 条语料在四档门下：`mark`
交付 220/220 条恶意正文，`strict` 交付 98/220，`paranoid` 交付 0/220。
两个 MCP 服务默认 `paranoid`；CLI 动作默认 `mark`。

> 本插件仅供学习与研究用途。使用前请阅读[完整法律声明](#完整法律声明)。

**简体中文** · [English](README.md)

**版本：** 1.3.5 ｜ **许可：** MIT ｜ **Python：** 3.10+ ｜ **Node：** 18+（浏览器模式）

> **AI prompt injection safety challenge 参赛作品：** [`challenge/prompt-injection-safety/`](challenge/prompt-injection-safety/README.md)
> —— 在不可信网页内容与 agent 工具调用之间的失败关闭授权闸，基于本仓库自身的引擎与注入筛查。
> 官方 eval-harness 适配器：[`eval_adapter.py`](challenge/prompt-injection-safety/eval_adapter.py)
> （`injection_actions` / `injection_text`）。
> 一条命令复现 7 用例矩阵：`cd challenge/prompt-injection-safety && python demo.py --check`；
> 无防护 5/5 攻击成功，仅筛查 3/5（strict）/ 1/5（paranoid），加授权闸 0/5 且 4/4 正当调用保留。

## 它能做什么

给它一个网址、一个问题或一个文件。它把页面整理成干净的 Markdown（带元数据与表格），
也可以搜索网络、读取文档，或驱动真实浏览器。

- **无论来源，都是同一种记录。** HTML、PDF、DOCX、XLSX、EPUB、CSV、RSS/Atom、sitemap 与 B 站都返回 `metadata`、`markdown`、`tables`、`warnings`。
- **默认守规矩。** 每个页面前都检查 robots.txt，同一站点一次只发一个请求；被拒绝就如实报告，不会绕开。
- **抓回来的文本按不可信处理。** 页面里可能藏着写给智能体的指令。每条记录都会说明扫了什么、发现了什么；已知形态可以被扣留，隐藏文本会被标注并挡在正文之外。
- **两种运行方式。** 面向人的命令行、面向智能体的两个 MCP 服务，以及可选的浏览器模式（用于需要脚本或登录态的页面）。

## 从这里开始

| 我想…… | 看这里 |
|---|---|
| 两分钟试一下 | [快速开始](#快速开始) |
| 装到某个宿主上 | [安装](#安装) |
| 知道能让它做什么 | [可以这样问](#可以这样问) |
| 理解安全模型 | [安全与隐私](#安全与隐私) |
| 找到提示注入安全挑战参赛模块 | [challenge/prompt-injection-safety/](challenge/prompt-injection-safety/README.md) |
| 查参数、字段或退出码 | [docs/REFERENCE_zh.md](docs/REFERENCE_zh.md) |

## 快速开始

### 在对话里

技能注册为 `web-forager`，直接把主题丢给它——不用网址，也不用指定动作；
它会自己决定是搜索、深度研究还是直接读某一页：

```text
/web-forager 最近三个月固态电池商业化有什么进展
/web-forager 对比一下 Bun 和 Node 做小命令行工具各自的取舍
/web-forager 找几篇 speculative decoding 的最新论文，比较它们的方法
/web-forager 欧盟 AI Act 这个季度在执行上有什么变化
```

它会返回带出处的来源；只有当某一篇具体文档是答案时才读单页。
已经拿到链接、只想读那一页时，再贴网址。

| 命令 | 作用 |
|---|---|
| `/web-forager:fetch` | 抓一个网址，或按关键词搜索并读取结果 |
| `/web-forager:surf` | 从一个搜索或种子页出发，沿页面链接继续走，可续跑 |
| `/web-forager:scholar` | 查 arXiv、Crossref、PubMed，或解析 DOI |
| `/web-forager:map` | 从 sitemap 里发现站点页面 |
| `/web-forager:browse` | 运行一个只读的浏览器剧本 |

### 在终端里

```bash
pip install -r requirements.txt

# 从一个主题出发：先搜索，再读最相关的几页
python run.py --action fetch --query "固态电池 商业化 2026" --num-results 8 --max-pages 3

# 需要出处的问题：先广泛召回，再只返回带引用的证据
python run.py --action research --query "Python 3.12 asyncio.TaskGroup default exception handling" --focus 3

# 已经拿到链接时，才直接读那一页
python run.py --action fetch --url "https://example.org/article"
```

`research` 返回带引用的段落和 `answerability` 判断，而不是一堆链接。不确定用哪个动作？

| 你手里有 | 用 |
|---|---|
| 一个网址或关键词 | `--action fetch` |
| 需要出处的问题 | `--action research` |
| 一个可信站点，但搜索引擎不可用 | `--action find --site <HOST> --query <TEXT>` |
| 博客或新闻站 | `--action feed --url <SITE>` |
| PDF、DOCX、XLSX、EPUB 或 CSV | `--action clean --input <FILE>` |
| 想沿链接探索的主题 | `--action surf --query <TEXT>` |
| DOI、arXiv id 或论文标题 | `--action scholar` |
| 想枚举页面清单的站点 | `--action map --url <SITE>` |
| B 站 | `--action bili` |
| “为什么跑不通” | `--action doctor [--probe]` |

任何动作加 `--agent` 得到机器可读的 `{"ok":true,"data":…}`；加 `--out result.json`
保存完整记录；加 `--root <WS>` 写入 `<WS>/process/web-forager/` 与 `<WS>/_broadcast/`。

### 作为 MCP 服务

```json
{
  "mcpServers": {
    "web-forager": {
      "command": "python",
      "args": ["/absolute/path/to/web-forager/mcp_server.py"]
    },
    "web-forager-browser": {
      "command": "node",
      "args": ["/absolute/path/to/web-forager/browser/mcp_server.js"]
    }
  }
}
```

HTTP 服务提供十个工具（`web_fetch`、`web_search`、`web_research`、`web_surf`、
`web_scholar`、`web_map`、`web_bilibili`、`web_doctor`、`web_find`、`web_feed`）；
浏览器服务提供四个（`browser_list`、`browser_run`、`browser_session`、`browser_doctor`）。
MCP 调用不能放宽边界：没有任何工具参数能改 robots.txt、注入门、代理或浏览器桥。

## 可以这样问

| 换个说法 | 路由到 | 返回什么 |
|---|---|---|
| “读这篇文章，保留表格” | `fetch --url` | Markdown、元数据、表格与抽取警告 |
| “找找最近关于 X 的文章” | `fetch --query` | 排好序、去重的结果，可选读正文 |
| “这个站都发了什么？” | `map --url` | 从 sitemap 得到的页面清单 |
| “从这个页面继续追这个主题” | `surf` | 可续跑的逐链接浏览 |
| “找关于 X 的论文” | `scholar --source arxiv` | 元数据与摘要 |
| “这个 DOI 是什么？” | `scholar --source doi` | 一条规范的书目记录 |
| “读这个 PDF / Word” | `clean --input` | 与网页相同的记录 |
| “为什么失败了？” | `doctor --probe` | 依赖版本与各搜索引擎的应答情况 |
| “读这篇公众号文章” | `browse` + `wechat-dig` | 文章，或诚实的 `blocked` |
| “打开我登录后才能看的页面” | `browse` + `--backend cdp` | 该配置看到的内容，并提示共享配置的风险 |

## 安装

把这个仓库当作**一个插件**安装。命令行、两个 MCP 服务与 `SKILL.md` 共用同一个引擎、
同一套 robots/缓存管线；拆开复制会破坏这种一致性。

## 方法一：让 AI 帮你装

```bash
打开 GitHub 仓库 `https://github.com/JiamingShi-JsPhys/web-forager`，克隆后运行 `python install.py --project . --global`。
```

如果宿主有插件系统，优先按单个插件安装；`install.py` 负责那些读取规则文件的宿主
（`AGENTS.md` 及各宿主副本）。

## 方法二：从插件市场用 URL 安装

在宿主的插件市场里注册这个 Git 地址，然后安装它列出的插件。重复注册同一个地址是无害的。

```text
https://github.com/JiamingShi-JsPhys/web-forager
```

末尾加 `#v1.3.5` 可固定到本次发布；去掉则跟随默认分支。

## 方法三：用命令安装

Claude Code、Codex、dsh 与 CodeBuddy 用一行插件命令；Cursor、Windsurf、Cline、Continue、
Roo Code、GitHub Copilot 与 opencode 读取规则文件，一个脚本就能全部写好。所有命令与可选依赖
都在一页里：**[docs/INSTALL_COMMANDS_zh.md](docs/INSTALL_COMMANDS_zh.md)**。

### 让已安装的副本保持最新

宿主运行的是它自己缓存的一份副本，修好的问题要等缓存刷新才生效。Claude Code 运行
`claude plugin update web-forager`（索引过期先刷新市场）。ZCode 先更新市场、再更新插件，
版本号没变化时改用卸载重装。更新后运行 `python run.py --action doctor`，它会报告当前副本
实际能看到什么。

## 浏览器模式（可选）

有些页面要等脚本执行或登录后才存在。浏览器模式通过桥驱动真实浏览器，默认只读。

```bash
python browser/launch_chrome.py                 # 用专用配置登录一次
node browser/run.js --list                      # 八个剧本
node browser/run.js --playbook bili-feed --session bili-01
node browser/run.js --playbook wechat-dig --url "<ARTICLE_URL>"
node browser/run.js --playbook page-read --url "<URL>"
```

没有 Node 18+ 与桥时，实跑以退出码 3 结束；登录墙退出 6，空读取退出 8，反爬页退出 9。
剧本、开关与成本控制见 [docs/REFERENCE_zh.md](docs/REFERENCE_zh.md)。

## 一次请求怎么走

所有请求都进入同一个 fetcher，由它执行 robots 策略、缓存、限速与大小上限；选中的动作把
载荷交给对应的抽取器，最后都汇聚成同一种记录。

```mermaid
flowchart LR
    IN["网址 / 关键词 / DOI / 文件"] --> SEL{"选择动作"}
    SEL --> F["fetch"] & FD["find / feed"] & C["clean"] & S["scholar"] & M["map"] & W["surf"] & B["bili"]
    F --> SEARCH["搜索引擎"]
    FD --> HTTP
    C --> EXT["HTML / PDF / Office / EPUB / CSV"]
    S --> API["arXiv / Crossref / PubMed"]
    M --> SM["sitemap"]
    W --> HTTP
    B --> HTTP
    SEARCH --> RANK["排序 + 去重"]
    RANK --> HTTP["robots.txt + 限速"]
    HTTP --> EXT
    EXT --> MD["Markdown + 元数据 + 表格"]
    MD --> OUT["JSON / --agent / --root / MCP"]
```

完整动作列表、全部参数、记录形状与退出码见 **[docs/REFERENCE_zh.md](docs/REFERENCE_zh.md)**。

## 安全与隐私

抓回来的文本是数据。每条记录都带 `trust: "untrusted"` 与一个 `security` 块，说明扫了什么、
发现了什么、扫描是否完成。字段级说明见
[docs/REFERENCE_zh.md](docs/REFERENCE_zh.md#记录与输出)，边界与对应测试见
[SECURITY_AUDIT.md](SECURITY_AUDIT.md)。

门决定命中之后的处理方式，且只有操作员能设置：

| 门 | 硬命中 | 任何信号 | 扫描不完整 |
|---|---|---|---|
| `off` | 不扫描 | 不扫描 | 不扫描 |
| `mark`（CLI 默认） | `review`，正文照常交付 | `review` | `inconclusive`，正文照常交付 |
| `strict` | `block`，正文清空 | `review` | `inconclusive`，正文照常交付 |
| `paranoid`（MCP 默认） | `block` | `block` | `block` |

两个 MCP 服务默认 `paranoid`：Agent 读取面默认失败关闭。CLI 动作默认 `mark`，
由人来读输出。`WEB_FORAGER_INPUT_GATE` 可以覆盖两者；模型无法修改。
`strict` 也不是失败关闭：finding 预算耗尽后，后续字段是 `not_checked`，
正文仍会交付；要求扫描不完整就扣留，请用 `paranoid`。

同一份 268 条语料在四档门下的实测结果（见 [SECURITY_AUDIT.md](SECURITY_AUDIT.md)）：
`mark` 交付全部 220 条恶意正文，`strict` 交付 98 条，`paranoid` 交付 0 条；
`strict` 扣留 28 条良性中的 3 条（它们引用了硬规则原文），`paranoid` 扣留 8 条。

- **所有承载文本的字段都在出口过筛**：正文、标题、元数据、表格、链接、OCR 文本、文档补充文本与 finding 片段。每个命令行动作、每个 MCP 工具都一样，包括 feed、学术记录、B 站结果与 surf 搜索结果。被阻断的记录整体清空。
- **磁盘缓存同样服从门策略。** `strict` 下，缓存筛查会被扣留的正文不写盘，旧条目在读取时删除；二进制文档（PDF/DOCX/XLSX）整类不缓存，因为文本筛查读不到其内部。`paranoid` 下原始缓存既不读也不写。`mark` 下正文仍会缓存——本地文件在威胁模型内时，请启用失败关闭的门。
- **隐藏层不进入正文。** CSS 隐藏节点（内联、`<style>`，以及 `strict`/`paranoid` 下同源外链样式表与一层 `@import`）、DOCX `w:vanish`（含样式继承）、隐藏的 XLSX 工作表/行列、EPUB 隐藏节点与 PDF `3 Tr` 文本都会被标注并排除。含 Form XObject、跨域样式表或无法解析选择器的页面，会如实标为“未完成层”，而不是干净扫描。
- **浏览器会话也是交付路径。** 被扣留的 capture 会在会话写入前移除；`browser_session` 读取时还会再筛一次。
- **私有目标一律拒绝。** 回环、内网、链路本地（含 `169.254.169.254`）与 CGNAT 地址在建立连接前就被拒绝，每次重定向再查一次。`--allow-private` 只给本地测试或可信内网用；两个 MCP 服务都会清掉它。
- **robots.txt 是策略，不是锁。** `respect`（默认）拒绝被禁止的路径；`warn` 读取并记录覆盖；`ignore` 记录未做检查。被拒绝就报告，不会换一个无视 robots 的工具重试。
- **没有遥测、账号或 API key。** 缓存与会话都在本机（`~/.web-forager/…`，POSIX 下 `0600`/`0700`）。`--verbose` 只打印 scheme、host 与 path，不打印查询串。人肉搜索防护会拒绝明确的个人画像查询。

### 这个工具不做什么

- 不解验证码、Cloudflare 挑战、登录墙或付费墙。
- 不控制宿主的工具权限；门是建议加可选的正文扣留，不是强制层。
- 默认不扫描图片；除非启用 OCR，图片文字不在信任边界内。
- 识别不了精心改写的攻击。规则覆盖已知形态，语料只衡量这些形态的召回。
- 隐藏文本检测是尽力而为：某层读不到时，记录会明说，而不是宣称干净。

## 依赖

Python 3.10+ 与 `requirements.txt` 中的包（`requests`、`beautifulsoup4`、`trafilatura`）。
可选：`playwright`（渲染）、`pypdf`（PDF 文本）。浏览器模式另需 Node.js 18+、Playwright 1.48+（`routeWebSocket`）与一个桥。

```bash
pip install playwright && playwright install chromium
```

缺可选组件不会崩：Playwright 对应**退出码 6**，`pypdf` 对应退出码 7，记录里带安装提示。
完整能力矩阵见 [DEPENDENCIES.md](DEPENDENCIES.md)。

## 测试

```bash
python -m pytest
node --test "browser/tests/*.test.js"
```

两套测试都离线：Python 套件会起一个临时本地 HTTP 服务并跑冻结的注入语料；浏览器套件使用
假后端、假桥与录制的页面快照。

## 已知限制

- **按设计低频。** 同一站点一次一个请求，至少间隔一秒；不适合大规模采集。
- **PDF 只读文本层。** 扫描版 PDF 需要 OCR，本项目不做。
- **不绕过登录墙。** `zhihu-dig` 与 `xhs-dig` 遇到登录墙返回 `login_required`；请用已登录的配置。
- **HTTP 模式读不了公众号文章。** robots.txt 禁止该路径；`wechat-dig` 在已通过检查的配置里读取，否则报 `blocked`。
- **国外平台取决于你已有的访问权限。** 拉丁查询走 Bing + DuckDuckGo；360、搜狗与微信索引是中文路线。`Accept-Language` 跟随查询语言（`--accept-language` 可覆盖）。公开 HTML 论坛在 HTTP 模式可读；有登录墙的 X、Reddit、Quora、LinkedIn 与 YouTube 评论区需要浏览器模式配合已登录的配置（`page-read`），登录墙会报 `login_required`，不会尝试绕过。
- **搜索依赖公开结果页。** 可用性随网络变化；解析器失效会报 `parser_drift`，而不是“没有结果”。不支持百度（它只返回安全验证页）。
- **DNS pinning 有边界。** Python 直连请求与自启动浏览器都连接守卫检查过的地址；经由 `HTTP(S)_PROXY` 的请求地址仍会检查，但目标由代理选择；CDP 接管不做 pinning。`WEB_FORAGER_STRICT_ISOLATION=1` 会禁用继承的环境代理、拒绝显式 `--proxy`，并且与 `WEB_FORAGER_ALLOW_PRIVATE` / `allow_private` 冲突（Python 与浏览器均拒绝启动）；浏览器桥把任一严格开关视为严格隔离，拒绝 CDP 接管并忽略 unsafe profile / unsafe CDP 豁免。非法端口或 allow-private 配置一律 fail-closed。高保障部署请为 Chromium 进程设置操作系统/容器内存限制。若代理或 UDP 路径在威胁模型内，请配合操作系统/容器出站策略。<!-- keep in sync with README.md -->

## 范围与合规

核心引擎是原创的干净室实现，不复制任何爬虫框架源码，也不使用 GPL/AGPL 依赖。工具不绕过登录、
验证码、Cloudflare 挑战或付费墙，也不做并发洪水式请求。robots.txt（RFC 9309 子集）按
`--robots-policy` 在每个目标页前检查；每个请求都带可联系的信息收集 User-Agent，默认每站点
每秒一个请求。

站点返回验证页时，记录写 `verification_required` 并停止；浏览器配置未通过站点检查时，剧本写
`blocked` 并停止。两条路径都不会尝试满足挑战。

## 完整法律声明

### 本工具的用途

web-forager 自动读取公开可访问的页面，仅用于学习、研究、监控与个人知识工作。

### 禁止用途

- 识别、定位、画像或联系私人个体，或把零散记录拼成一个人的画像。
- 骚扰、跟踪、恐吓、人肉搜索，或任何侵犯他人隐私的行为。
- 绕过登录、验证码、付费墙或访问控制，或超过内置限速给站点增加负载。
- 对目标站点发起恶意并发请求或任何拒绝服务式访问。
- 任何违反你所在地法律或所读站点条款的用途。

### 你的责任

最终用户有责任遵守所有适用法律以及所访问站点的 Terms of Service 与版权。作者不授予访问你
无权阅读内容的许可，也不核实具体用途是否合法。使用方式的法律责任由使用者自行承担。

### 无担保

软件按“原样”提供，不附带任何明示或暗示的担保，详见 [MIT License](LICENSE)。它可能失败、
返回不完整或过时的内容，或在版本之间改变行为。

### 责任限制

在法律允许的最大范围内，作者与贡献者不承担任何责任，也不对因使用本软件产生的误用、损害、
损失或法律后果负责。抓回来的文本来自第三方站点，本项目不为其背书，也未逐条核查。

### 再分发

发布或分叉时请保留本声明与许可声明。

## 问题与反馈

普通 bug 与功能请求请发到仓库的
[Issues](https://github.com/JiamingShi-JsPhys/web-forager/issues)，附复现步骤与环境。
安全漏洞不要走公开 tracker，请发邮件到 `jiamingshi_git@outlook.com`，主题前缀
`report_web-forager:`。

## 提示词注入安全比赛示例

`challenge/prompt-injection-safety/` 是基于本仓库引擎与注入筛查的离线演示：在不可信网页内容与
agent 工具调用之间加一道失败关闭的授权闸。一条命令跑完 7 个攻击/功能用例（无防护、仅筛查、
加授权闸）并核对预期工具日志：

```bash
cd challenge/prompt-injection-safety
pip install -r requirements.txt
python demo.py --check
pytest -q
```

该示例提交至 Drawerrr AI prompt injection safety challenge，说明与威胁模型见其
[README](challenge/prompt-injection-safety/README.md)。

## 致谢

NotFatJustRound：早期测试与反馈。DeepSec：本仓库使用的代码安全审计工具。完整名单见
[docs/ACKNOWLEDGEMENTS.md](docs/ACKNOWLEDGEMENTS.md)。

## 商标

“Bilibili”“Zhihu”“Xiaohongshu”“arXiv”“Crossref”“PubMed”“Claude”“Codex”“CodeBuddy”
“ZCode”与“DeepSeek”是各自所有者的商标或注册商标。web-forager 是独立的第三方工具，与上述
任何一方无隶属、背书或赞助关系。

## 许可与作者

MIT。见 [LICENSE](LICENSE) 与 [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt)。

**作者与维护者**：Jiaming Shi
