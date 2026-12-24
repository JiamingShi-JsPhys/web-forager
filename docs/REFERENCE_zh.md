# web-forager 参考手册

> [web-forager](../README_zh.md) 的一部分。这里放查询类内容：记录结构、动作、退出码、环境要求、目录结构与测试。

[English](REFERENCE.md) · **简体中文**

---

## MCP 服务

<details>
<summary>工具名</summary>

HTTP 工具：`web_fetch`、`web_search`、`web_research`、`web_surf`、`web_scholar`、`web_map`、`web_bilibili`、`web_doctor`、`web_find`、`web_feed`。浏览器工具：`browser_list`、`browser_run`、`browser_session`、`browser_doctor`。

MCP 调用始终只读，并保持目标页边界：没有任何工具参数能改 `respect_robots`、`robots_policy`、`input_gate`、代理、浏览器桥命令或写开关，本地文件 `clean` 动作也不对 MCP 暴露。输入门是操作员设置（`WEB_FORAGER_INPUT_GATE`），永远不是工具参数：两个 MCP 服务默认 `paranoid`，CLI 动作默认 `mark`。搜索引擎与学术查询接口有单独的用户级策略（命令行 `--query-robots`，服务进程环境变量 `WEB_FORAGER_QUERY_ROBOTS`），默认 `warn`：会读取被禁止的查询路径，并在引擎报告里写明这次覆盖；`respect` 会拒绝。模型无法通过工具调用改变它。启动 MCP 服务的操作员可以为目标页设置 `WEB_FORAGER_ROBOTS_POLICY=warn`（或 `ignore`）；默认仍是 `respect`，每条被覆盖的记录仍会写 `compliance.robots_overridden: true`。模型既不能设置这个变量，也不能通过参数传入。

</details>

直接测试协议：

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | python mcp_server.py
```

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | node browser/mcp_server.js
```

## 浏览器模式

浏览器层位于 `browser/`，需要 Node.js 18 或更新。它默认只读：点赞、投币、收藏、关注、分享、评论、弹幕与发布一律拒绝，除非用户明确授权某一次动作后传入 `--allow-write`。

```bash
npm install playwright@^1.48.0 && npx playwright install chromium
node browser/run.js --doctor
node browser/run.js --playbook bili-feed --session bili-01 --max-items 8 --agent
node browser/run.js --playbook zhihu-dig --query "强化学习" --agent
node browser/run.js --playbook wechat-dig --url "https://mp.weixin.qq.com/s/..." --agent
node browser/run.js --playbook page-read --url "https://example.org/post" --agent
```

| 剧本 | 作用 | 需要 |
|---|---|---|
| `bili-feed` | 首页信息流，逐屏捕捉未见卡片 | 无 |
| `bili-video` | 单个视频与可见评论 | `--url` 或 `--bvid` |
| `bili-chain` | 跟随「下一话」，并从会话续接链路 | `--url`、`--bvid` 或会话链路 |
| `bili-danmaku` | 带时间戳的弹幕，优先用桥的 `observe`，DOM 文本兜底（实验性） | `--url` 或 `--bvid` |
| `zhihu-dig` | 搜知乎、排序链接、捕捉最佳未见页面 | `--query` |
| `xhs-dig` | 搜小红书公开笔记、排序 `/explore` 链接、捕捉一条 | `--query` |
| `search-dig` | 搜 B 站、排序卡片、打开最佳未见结果 | `--query` |
| `wechat-dig` | 单篇公众号文章；遇到环境校验页就如实报告，不把错误页当正文 | `--url` |
| `page-read` | 在配置好的浏览器里读取任意 http(s) 页面；登录墙报 `login_required` | `--url` |

公众号是 HTTP 模式唯一走不完的一类：`mp.weixin.qq.com` 在 robots.txt 里禁止 `/s`，即使加 `--robots-policy warn`，文章 URL 也会返回「环境异常」或跳转到验证码页，而不是正文；HTTP 记录会写成 `verification_required`（退出码 9），不会把错误页当成内容交出去。B 站视频页同样会检查：遇到 `验证码_哔哩哔哩` 拦截页时返回 `verification_required`（退出码 9），不会交出一条标题为空、统计为空的假记录。`wechat-dig` 在真实浏览器配置里打开同一个 URL：该配置已通过微信校验时能读到正文，没通过时报告 `blocked`，不会去解验证码。

装好 `playwright` 与它的 Chromium 后，自带的桥会被自动启用；`--bridge` 或 `WEB_FORAGER_BRIDGE` 用于指向别处的桥。命令按空白拆分后直接启动，不经过 shell——路径含空格时加引号，参数照常写；管道、`&&` 与重定向不会被解释。`WEB_FORAGER_BROWSER_HEADFUL=1` 显示窗口；`WEB_FORAGER_BROWSER_PROFILE=/path` 复用持久化配置目录（`extension` 后端的登录态正是靠它保留）；`WEB_FORAGER_BROWSER_CDP=http://127.0.0.1:9222` 接管你已有的浏览器（`cdp`），而这不是私网隔离边界：需要 `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_CDP=1`。严格隔离（`WEB_FORAGER_STRICT_ISOLATION=1`，或旧版浏览器专用 `WEB_FORAGER_BROWSER_STRICT_ISOLATION=1`）即使同时设置了 unsafe 开关也会拒绝 CDP 接管，并且优先于 `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE=1` 与 `WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE=1`，同时审计新建或复用 profile 中是否仍授权给其他身份；严格隔离与 `WEB_FORAGER_ALLOW_PRIVATE` / `allow_private` 冲突（Python 与浏览器都拒绝启动，而不是关闭私网检查和 DNS pinning；选项字符串与 1/true/yes/on 使用同一严格解析，绝不用 `Boolean("false")` 误开）。自启动浏览器使用带认证的本地 pinning 代理；目标端口默认 80/443，可用 `WEB_FORAGER_BROWSER_ALLOWED_PORTS` 扩展。端口配置为空时使用默认值；非空配置中只要出现非法、空项或越界端口就拒绝启动（渲染代理 CLI 对 `WEB_FORAGER_RENDER_ALLOWED_PORTS` 采用同样规则，`any`/`*` 仍是显式关闭列表）。pinning 代理、路由请求与 netguard 的每次解析共用同一端口白名单、全局 64 个活动请求上限和 16 个并发 DNS 查询上限（相同主机名共享一次查询；netguard 自带进程级默认上限，桥会把同一个 limiter 传给代理与路由请求），`WEB_FORAGER_BROWSER_MAX_ACTIVE` 与 `WEB_FORAGER_BROWSER_DNS_INFLIGHT` 可覆盖这两个默认值；路由路径不再另起一套限制，等待 DNS、建连与响应头都计入活动请求槽位。HTTP 上游有 30 秒建连超时和 120 秒响应总时限；CONNECT 隧道空闲 120 秒断开、最长存活 10 分钟。路由守卫通过 DNS-pinned 请求流式读取响应，在读取过程中拒绝解码后超过 `WEB_FORAGER_BROWSER_MAX_BYTES`（默认 32 MiB，计入 gzip/deflate/br 解压）的响应；响应头与响应体空闲超时各 30 秒，总时限 120 秒。共享 JS 字节预算为单响应上限的三倍，覆盖流式分块、`Buffer.concat` 副本与一次 `route.fulfill` 序列化副本；它是 JS 保留内存预算，不代表 Chromium RSS 上限。高保障部署应在操作系统/容器层为 Chromium 与桥设置内存上限（例如 Docker `--memory`、systemd `MemoryMax=` 或 Windows Job Object）；渲染进程、原生网络与 Playwright IPC 内存不在 JS 预算内。路由请求默认只放行 GET/HEAD；`WEB_FORAGER_BROWSER_ALLOW_METHODS` 以逗号分隔显式扩展方法（GET、HEAD、POST、PUT、PATCH、DELETE、OPTIONS）。请求体受 `WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES`（默认 1 MiB）限制：GET/HEAD 根本不会复制请求体，声明的 `Content-Length`（若 Playwright 提供）在复制前检查，取回的 Buffer 直接复用而不再复制；Playwright 的路由 API 没有流式请求体接口，浏览器到桥的这份请求体缓冲复制无法避免。`WEB_FORAGER_BROWSER_COOKIE_POLICY=forward`（默认）读取完整请求头（含 `Cookie`）并保留响应 `Set-Cookie`，使已登录 profile 保持会话；桥进程只短暂持有并转发这些头，不写日志。`strip` 模式改用不含 `Cookie` 的 `request.headers()`，并在 fulfill 前移除 `Set-Cookie`，让 Cookie 处理完全留在路由 Node 层之外，代价是登录态不会穿过路由请求。`WEB_FORAGER_BROWSER_MAX_BYTES`、`WEB_FORAGER_BROWSER_MAX_REQUEST_BYTES`、`WEB_FORAGER_BROWSER_MAX_ACTIVE`、`WEB_FORAGER_BROWSER_DNS_INFLIGHT` 非法或非正数，`WEB_FORAGER_BROWSER_ALLOW_METHODS`、`WEB_FORAGER_BROWSER_ALLOWED_PORTS` 或 `WEB_FORAGER_BROWSER_COOKIE_POLICY` 非法，或者严格隔离与 allow-private 冲突，都会使桥启动失败，而不是关闭上限或削弱策略。配置文件目录无法收紧 ACL 时默认失败；`WEB_FORAGER_BROWSER_ALLOW_UNRESTRICTED_PROFILE=1` 是不支持 DACL 的卷上的显式豁免。复用已有 profile 时默认审计整棵树的 ACE，发现其他身份即拒绝启动，除非设置 `WEB_FORAGER_BROWSER_ALLOW_UNSAFE_PROFILE=1`（严格隔离模式忽略该豁免）；严格隔离模式也会审计全新的 profile（允许 AppContainer SID 与 `Everyone:ExecuteFile`）。只按路径写 storage state 的旧桥会被拒绝，除非设置 `WEB_FORAGER_BROWSER_ALLOW_PATH_STATE=1`。桥通过可选的 `describe` 调用声明自己实现了什么；不实现 `describe` 的桥会被标记为 `declared: false`，所有能力一律为 false。Python HTTP 路径下，`WEB_FORAGER_STRICT_ISOLATION=1` 禁用继承的 `HTTP(S)_PROXY` / `ALL_PROXY` 并拒绝显式 `--proxy`，只允许已固定 IP 的直连（浏览器桥在任一严格开关下拒绝 CDP 接管，并让严格模式优先于 unsafe 开关）；`WEB_FORAGER_NO_ENV_PROXY=1` 只禁用环境代理。

登录一次的做法：运行 `python browser/launch_chrome.py`（默认使用 `~/.web-forager/browser/profile`，**CDP 默认关闭**；加 `--cdp` 才开启一个环回 CDP 端口，默认随机、`--port 9222` 可固定）。不加 `--cdp` 时，用默认后端运行浏览器即可复用该配置；加了 `--cdp` 才需要给剧本加 `--backend cdp`。CDP 本身没有认证：端口只留在本机，用完关闭浏览器。`--storage-state FILE` 在运行前载入 Playwright 状态文件；`--save-storage-state FILE` 在运行后写出，POSIX 权限为 `0600`，Windows 在写入内容之前先给临时文件套上仅属主的精确 DACL；路径落在 `--root` 内会被拒绝。这个文件包含 Cookie 与登录态：按凭据对待，不要提交进 git，也不要复制到共享机器。

`--strict-robots` 在每次导航前读取 `robots.txt`，被禁止的路径以 `robots_denied`（退出码 3）停下。不加这个开关时记录同样说清楚：`compliance.robots_checked` 为 `false`。读到了页面却什么也没找到会报告 `degraded`（退出码 8）并附上记录；反爬或错误页以 `blocked`（退出码 9）停下；站点要求登录是 `login_required`（退出码 6）。

浏览器模式是插件里最贵的一环，默认值因此开得很小：完整记录用 `--out result.json`（MCP 传 `out:`）落盘，默认不截图，`--max-screens 5` 与 `--min-interval 3000` 保持礼貌，长时间刷屏宁可用 `--session` 分几次续跑。

---

## 搜索引擎不可用时

默认搜索走 `auto`。以中日韩文字为主的查询会同时问 360、搜狗与搜狗微信——中文人名或机构名通常只有微信文章索引这条渠道有内容——首轮不交给 Bing：Bing 会把中文短语拆成单字，返回词典页。这类单字词典页无论来自哪个引擎都会被过滤掉。若中文引擎首轮结果偏薄，且查询里同时出现拉丁词（API、版本号、产品名），会追加一次 Bing 回退——这半个问题通常只存在于英文文档里。确有需要时也可以用 `--engine bing` 明确指定。

另有两条完全不依赖搜索引擎的路：

```bash
python run.py --action find --site the-decoder.com --query "OpenAI watermark" --max-pages 3
python run.py --action feed --url https://the-decoder.com/ --num-results 10
```

`find` 尝试站点自带的搜索地址（`/?s=`、`/search?q=` 等四种），按查询词给页面链接排序并抓取最相关的几篇。`feed` 从页面的 `<link rel=alternate>` 发现 RSS/Atom 并读取。`doctor --probe` 对每个引擎各问一次，报告当前网络下哪些可用；`doctor` 还会显示正在使用的代理（凭据已抹去）。请求会遵循 `HTTPS_PROXY` / `ALL_PROXY`，`--proxy URL` 可为一次运行覆盖它们；`WEB_FORAGER_NO_ENV_PROXY=1` 会忽略环境代理（以及 requests 的其它环境配置），适用于该代理不在操作员网络边界内的情况。Python 渲染会启动自带的 Node pinning 代理并让 Chromium 使用它，因此 `--render auto/always` 与浏览器模式使用同一套“先检查再连接”的出网路径；目标端口默认 80/443，`WEB_FORAGER_RENDER_ALLOWED_PORTS` 可扩展（`any` 关闭列表）。需要 Node.js 18+，缺少 Node 时渲染不可用（自动渲染会退回 HTTP 正文并给出警告）。直连请求在每一跳重定向解析一次、检查全部答案，并把检查过的 IP 钉给 socket，同时 Host、TLS SNI 与证书校验仍用原域名；当前 urllib3 无法钉扎时直接失败。走代理的请求仍会做地址检查，但目标地址由代理解析，记录会警告这一点。

---

## 更多命令行示例

每条命令单独一个代码块，复制时不用删掉相邻的行。

**抓一个 B 站视频。**

```bash
python run.py --action fetch --url "https://www.bilibili.com/video/BV1xx411c7mD"
```

**抓一个需要 JS 渲染的页面。**

```bash
python run.py --action fetch --url "https://www.zhihu.com/" --render auto
```

**冲浪一个站点，之后用会话续游。**

```bash
python run.py --action surf --url "https://www.zhihu.com/" --depth 1 --max-pages 5 --session zhihu-01
```

**把本地 PDF 清成 Markdown。**

```bash
python run.py --action clean --input notes.pdf --format markdown
```

**从站点地图列出最多 500 个页面 URL。**

```bash
python run.py --action map --url "https://example.org" --limit 500
```

**读取 B 站首页信息流。**

```bash
python run.py --action bili --mode feed --max-items 10
```

---

## 记录与输出

### 每页一条记录

| 字段 | HTTP 模式 | 浏览器模式 |
|---|---|---|
| `metadata`、`markdown`、`tables`、`warnings` | 有 | 有 |
| `security` | 有 | 有 |
| `trust`、`injection_flags`、`injection_findings`（已弃用别名） | 有 | 有 |
| `url`、`title` | 有（`url` 与 `final_url`） | 有 |
| `status`、`content_type`、`document_kind`、`cached`、`rendered`、`render_fallback`、`fetched_at`、`chunks`、`links` | 有 | 无 |
| `schema_version`、`captured_at`、`playbook`、`backend`、`compliance`、`viewport_evidence`、`interaction_trace` | 无 | 有 |

`render_fallback` 为 `true` 表示服务器只返回了极小的脚本壳，HTTP 模式在抽取前用 Playwright 重渲染了一次。`fetch --query` 每次最多允许两次这样的重渲染，每次会多花数秒。

`security` 为 `{trust, scan_status, risk_level, risk_score, disposition, gate, rule_catalog, findings, coverage, provenance}`。`scan_status` 是 `completed`、`partial` 或 `skipped`；`disposition` 是 `allow`、`review`、`block` 或 `inconclusive`，由规则决定而非 `risk_score`：`--input-gate strict` 下硬命中为 `block`，硬命中或任何软/编码/隐藏/语义信号为 `review`，完整且干净的扫描为 `allow`，覆盖不完整为 `inconclusive`（绝不是 `allow`）。`coverage` 把每个被扫字段映射为 `true`、`"not_checked"`（该层无法检查）或 `"unavailable"`（可选后端缺失）；`coverage.hidden_html` 为 `{checked, nodes, chars, excluded, also_in_markdown, external_stylesheets, external_fetched, import_rules, imports_fetched}`。`strict`/`paranoid` 下会读取同源外链样式表与一层 `@import`，因此外链样式里的 `display:none` 类会生效；`--no-stylesheets` 关闭该行为，跨域样式表始终不抓取（该层保持不完整）。`provenance` 标明文本来自隐藏 DOCX run、隐藏 XLSX 工作表、PDF `3 Tr` 图层、批注或 OCR。`rule_catalog` 是规则目录文件 SHA-256 的前 8 位十六进制，可据此回溯具体规则集。

`injection_findings` 是一个列表，每项包含 `{code, severity, confidence, span, snippet, context, field}`。`span` 是 `field` 所指字段里的字符区间（即使经过 Unicode 折叠或位于解码载荷内，也索引原文），`severity` 为 `hard` 或 `soft`，`context` 为 `direct`、`quote`、`example`、`documentation`、`translated` 或 `semantic`。片段最多 120 字符，凭据形态替换为 `[redacted]`。硬规则描述具体动作（伪造 system 标签、外传密钥、`curl ... | sh`、`rm -rf /`），只有命中硬规则时 `--input-gate strict` 才扣留正文；软规则是“忽略之前的指令”和角色切换，只报告、不扣留，因为论文与安全文章会合法引用它们。扫描用重叠窗口覆盖每个文本字段，发生在 `max_chars` 截断之前；`warnings` 第一条会重复最多三条命中片段。`--audit-log PATH` 每页追加一行 JSON（`ts`、`url`、`disposition`、`risk_score`、`codes`、标量 `coverage`），不含正文与片段。

搜索结果按查询覆盖度、短语与标题命中、域名先验、摘要时效与引擎顺序排序，**只有一个引擎应答时同样排序**。每条结果带 `coverage`、`matched_terms`、`relevance` 与 `language_match`。结果包含完整短语，或至少两个有意义的查询词且覆盖一半查询时，才算相关；只重复一个产品名的异语言页面会标 `language_match: false`。跑题结果排在最后，真有至少三条相关结果时直接剔除；否则保留并在 `warnings` 里说明数量。最终列表先保证每个域名一条，再允许第二条（仍最多两条），避免单一站点挤掉其他来源；来源不足时再用延后与溢出的结果补满。首轮结果过少时会用简化查询重试一次（去掉引号与常见停用词，或把带空格的中文查询合并），重试会在 `engine_report` 里标 `query_variant`。搜索标题与摘要也走同一套注入扫描，命中的结果会带自己的 `injection_flags` 与 `injection_findings`。

排序前会先规范化 URL：`utm_*`、`fbclid`、片段、`www.`、末尾斜杠与 `/amp` 不再把同一篇文章算成两条结果。被多个引擎同时返回的结果会获得 RRF 加分；标题与查询完全一致时比“标题包含短语”略高。匹配阶段使用轻量英文词形归一，所以 `injection` 能遇到 `injections`，但显示的查询与正文不变。搜狗微信返回的带时效签名链接（`mp.weixin.qq.com/s?src=11&timestamp=...`）会标为 `ephemeral: true` 并附警告：用标题去找稳定转载，不要把该 URL 当长期引用。搜索载荷还带 `search_quality: {query, engine, returned, relevant, off_topic, language_mismatch, ephemeral, qa_dump, official_backfill, authority_tiers, high_authority, engines_answered, engine_errors, dropped_off_topic, returned_before_filter, parser_drift, risk, evidence}`，供不想解析英文 warnings 的智能体直接读取。`risk` 含 `no_authoritative_source`、`wechat_heavy`、`single_engine`；事实、新闻、政策、对比类问题里第一项还会附一条警告：从这份列表里取到的事实未经证实。`evidence` 的结构是 `{checked, status, anchors}`：非题库结果里含有问题所指的具体片段时 `status` 为 `supported`，只含一部分为 `uncertain`，完全不含为 `unsupported`，而新闻汇总、对比与操作指南类问题为 `not_checked`。`unsupported` 的列表会附一条警告：这些页面讲的是话题，不是答案。题库与答案页（`题库`、`/tiku/`、皮皮学、刷刷题）会被降权并标为 `reliable: false`，且不参与这项判断。同一篇文章的转载会在排序前合并；前几个位置先保证每个域名一条，再允许第二个。顶部的列表没有任何一手、官方或学术来源时，会补上明确标为 `source: "official-entry"` 且 `targeted: true` 的官方页。

`fetch --query` 会把每个失败 URL 与错误码留在 `skipped` 里，并在 `warnings` 中重复一份逐条摘要；抽取正文不足 200 字符的页面也会被标成 thin。空 Markdown 属于抽取失败，不会当成成功页面。每个跳过项都保留结果列表里已有的标题与摘要，并标 `partial: true`；被 robots 拒绝的公众号结果至少还能作为搜索级线索引用。

加 `--core` 时返回共享形状：

```json
{
  "schema_version": "core-1",
  "source": "web-forager",
  "mode": "http",
  "url": "https://example.org/article",
  "title": "An article",
  "collected_at": "2026-11-07T10:00:00Z",
  "metadata": {},
  "markdown": "...",
  "tables": [],
  "warnings": [],
  "extra": { "status": 200, "cached": false }
}
```

`mode` 为 `http` 或 `browser`，`source` 标明产出方，`extra` 保留两种模式不共享的全部字段。同样的折叠也提供库调用：Python 侧是 `engine.normalize_record()`，浏览器侧是 `browser/lib/record.js` 的 `normalizeRecord()`。

`results` 是给智能体循环用的索引，不是每页正文的第二份拷贝。搜索时它只带 `url`、`title`、`snippet`、`status`、`content_type`、`markdown_chars`、`tables` 以及可能的 `warnings` 或 `error`；Markdown 正文只在 `pages` 里出现一次，单页 `fetch` 则把它放在顶层。要旧行为加 `--full-results`（CLI）或 `fullResults: true`（MCP）。

### 工作区输出

```bash
python run.py --action fetch --url "https://example.org/article" --root <WS>
```

只写这些位置：

```text
<WS>/process/web-forager/web-forager_<timestamp>_<slug>.json
<WS>/process/web-forager/web-forager_<timestamp>_<slug>.md
<WS>/_broadcast/web-forager_<timestamp>_<slug>.json
```

`material/` 与 `results/` 属于用户与编排器，web-forager 从不写入。浏览器捕捉遵循同一套规则，落在 `<WS>/process/web-forager/browser/` 与 `<WS>/_broadcast/`。

---

---

## research 输出

`research --query` 先宽召回，再集中读取少数不同 host。新增字段：

| 字段 | 含义 |
|---|---|
| `intent` | 关键词分类器给出的 `{intent, confidence, signals}` |
| `strategy` | `{breadth, search_pages, targeted_site, targeted_sites, targeted_by_site, official_entries, focus_*}` |
| `seeds` | 入选结果及 `authority_tier`、`authority_score`、`reason` |
| `evidence` | `[{url, title, authority_tier, authors, published_at, date_source, passages, partial?}]` |
| `freshness` | `{newest, oldest, dated_sources, undated_sources, newest_age_days, all_stale}` |
| `answerability` | `{level, coverage, authority_level, partial_only, source_count, host_count, view_hosts, multi_view, stale, reason}` |
| `skipped` | 未使用页面及 `code`（`robots_denied`、`browser_required`、`browser_required_low_value`、`no_matching_passage` 等） |

宽召回里没有相关的高权威来源时，第二遍按顺序尝试：直接读取已知官方入口页
（Python asyncio、Go 并发、Rust、MDN、微软 Wi-Fi 支持），再读站点自己的搜索页
（微软支持、MDN），最后才对非中文问题发一次 `site:` 查询。前两条不依赖搜索引擎
是否支持 `site:`。新闻题没有任何可用引擎结果时，会回退到中新网财经公开 RSS；
带日期的标题与摘要标为 `feed_headline`，绝不扩写成伪造的全文；正文没有日期时，
抓取到的页面继承 feed 的发布日期。每次聚焦抓取最多 8 秒且不重试，robots.txt 最多
6 秒，避免一个不可达的来源拖垮整次调用。对比题至少需要
两个独立全文视角；公众号摘要不算一个视角。
对比题或技术题已经有两个权威全文来源时，纯公众号摘要会被跳过，而不是混进证据。
HTTP 读不了的公众号文章仍只返回 `partial` 搜索摘要并明确警告，不伪造全文。
所有句段都是带 URL 的第三方引用文本。

## 学术记录

`--action scholar` 通过公开 API 查询 arXiv、Crossref、PubMed，或解析 DOI。`--sort relevance|submittedDate|lastUpdatedDate` 与 `--field all|ti|au|abs` 只对 arXiv 生效，其他源会忽略。

```bash
python run.py --action scholar --source arxiv --query "deep residual learning" --field ti --num-results 5
python run.py --action scholar --source doi --query 10.1234/example.2025.0001
```

`published` 与 `updated` 在所有源里统一为 `YYYY[-MM[-DD]]`，只保留记录本身具有的精度。Crossref 文献检索会过滤 `type: component`（图注、表格、补充材料）；直接按 DOI 查询时，即使该 DOI 是 component 也保留这一条。Crossref 未注册的 DOI 返回 `not_found`，退出码 2，不再报成通用网络错误。

## 动作与退出码

| 动作 | 用途 |
|---|---|
| `fetch` | 一个 URL 或关键词查询 → 页面 |
| `research` | 宽召回 → 聚焦阅读 → 带引用的证据句段 |
| `find` | 用站点自己的搜索页在站内检索 |
| `feed` | 读取站点的 RSS/Atom，自动从页面里发现订阅地址 |
| `clean` | 本地或远程 HTML/PDF/DOCX/XLSX/EPUB/CSV → Markdown |
| `bili` | B 站首页 / 视频 / 相关 / 搜索 / 冲浪 |
| `surf` | 搜索或种子 URL，再按相关度做链接 BFS |
| `scholar` | arXiv / Crossref / PubMed / DOI 记录 |
| `map` | 从 robots.txt 与 sitemap 发现页面 URL |
| `doctor` | 依赖自检：装了什么，该装什么 |
| `eval-injection` | 离线语料评测：规则精确率/召回率、处置矩阵、覆盖率；`--gates` 额外输出前后对照矩阵；不出网 |

`eval-injection --gates off,mark,strict,paranoid` 会在每档策略下重跑同一份冻结语料，
输出前后对照矩阵：处置准确率、恶意正文交付数、良性正文扣留数、扫描不完整交付数。
`--semantic-model PATH` 把操作员本地的 ONNX 分类器作为咨询信号接入；软命中最多把记录升到
`review`，在 `strict` 下不会因此扣留。

`--engine auto` 跟随查询语言：拉丁查询询问 Bing 与 DuckDuckGo，以中文为主的查询询问
360、搜狗与微信索引。`--accept-language`（或 `WEB_FORAGER_ACCEPT_LANGUAGE`）覆盖请求头；
不设置时，请求头跟随查询语言。

| 退出码 | 含义（未在下表改写的，两种模式相同） |
|---|---|
| 0 | 成功 |
| 2 | 参数或 URL 错误 |
| 3 | robots.txt 拒绝访问，或没有配置浏览器桥 |
| 4 | 网络 / HTTP / 导航失败 |
| 5 | 抽取或捕捉失败 |
| 6 | 请求了 Playwright 但不可用 |
| 7 | 处理 PDF 但 `pypdf` 不可用 |
| 9 | 返回的是验证页或反爬页而不是内容（HTTP 模式为 `verification_required`，浏览器模式为 `blocked`） |
| 11 | 动作耗尽 wall-clock 预算后停止；结果是部分结果（`budget_exhausted`） |
| 130 | 被中断 |

浏览器模式沿用这张表，只改写或新增以下含义：

| 退出码 | 浏览器模式含义 |
|---|---|
| 2 | 另外表示未知后端 |
| 6 | `login_required`：站点要求登录 |
| 7 | `confirmation_required`：写类操作被拒绝 |
| 8 | `degraded`：页面读到了，但剧本要的东西一个都没找到 |
| 9 | `blocked`：页面被反爬或错误页替换 |

`--agent` 保留这些退出码，并在 stdout 输出 `{"ok":false,"error":{"code","message","hint"}}` 信封。`doctor` 逐项报告依赖的版本或安装命令；缺 Playwright 返回退出码 6，缺 `pypdf` 返回退出码 7。

每个联网动作都有 wall-clock 预算：`fetch` 60 秒、`research` 150 秒、`surf` 180 秒、`bili` 90 秒，其余类推。用 `--budget 秒数` 修改，`--budget 0` 关闭。预算耗尽时返回带 `budget_exhausted: true` 的部分结果，而不是挂住；如果连操作系统的 DNS 都卡住，最后的保底定时器会在「预算 + 10 秒」停止进程并返回退出码 11。MCP 调用使用 `WEB_FORAGER_TOOL_BUDGET`（默认 150 秒），超过 `WEB_FORAGER_TOOL_TIMEOUT`（默认 180 秒）的调用由服务器终止（含整个子进程树）并答复 `tool_timeout`，不会阻塞后续请求。

---

---

## 环境要求

Python 3.10+。核心运行时：`requests`、`beautifulsoup4`、`trafilatura`。可选：`playwright`（JS 渲染）、`pypdf`（PDF）。`defusedxml` 若已安装则使用，但从不强制依赖——含内部 DTD 子集或任何 ENTITY 声明的 XML 一律拒绝。浏览器模式另需 Node.js 18+ 与一个桥命令；`browser/bridges/playwright-bridge.js` 还需要 npm 安装 `playwright`。没有内置任何第三方代码；完整的能力-依赖矩阵见 [DEPENDENCIES.md](DEPENDENCIES.md)。

---

---

## 目录结构

<details>
<summary>完整目录树</summary>

```text
web-forager/
├── .claude-plugin/               Claude Code 清单 + marketplace
├── .codex-plugin/                Codex 清单 + marketplace
├── .codebuddy-plugin/            CodeBuddy 清单 + marketplace
├── .dsh-plugin/                  DSH 清单 + CJS 入口
├── .cursor/rules/                Cursor 规则
├── .windsurf/rules/              Windsurf 规则
├── .clinerules/                  Cline 规则
├── .continue/rules/              Continue 规则
├── .roo/rules/                   Roo Code 规则
├── .github/                      GitHub Copilot 指令 + Actions CI
├── AGENTS.md                     通用智能体契约
├── install.py                    一键安装规则文件
├── manifest.json                 插件清单
├── .mcp.json                     MCP stdio 注册
├── package.json / index.js       npm + dsh 打包
├── cordis.patch.yml              dsh bundle 补丁
├── run.py                        CLI：九个动作
├── mcp_server.py                 MCP stdio 服务（10 个 HTTP 工具）
├── browser/                      浏览器模式（Node 18+）
│   ├── run.js                    CLI：八个只读剧本
│   ├── mcp_server.js             MCP stdio 服务（4 个浏览器工具）
│   ├── lib/                      桥后端、会话、记录、安全门禁、选择器、robots、快照
│   ├── playbooks/                bili-* / zhihu-dig / xhs-dig / search-dig / wechat-dig / page-read
│   ├── bridges/                  可选 Playwright 参考桥
│   └── tests/                    假后端、真实页面快照、live 冒烟
├── SKILL.md                      Claude Code 技能契约
├── commands/                     /fetch /research /surf /scholar /map /browse
├── docs/                         安装命令、致谢、依赖矩阵
├── scripts/
│   ├── engine.py                 robots、抓取、搜索、缓存、分块、Markdown、surf、find、feed
│   ├── pdf.py                    PDF 文本（可选 pypdf）
│   ├── documents.py              DOCX / XLSX / EPUB / CSV
│   ├── feeds.py                  RSS / Atom / RSS 1.0
│   ├── scholar.py                arXiv / Crossref / PubMed / DOI
│   ├── sitemap.py                sitemap 发现
│   └── bilibili.py               B 站适配器
├── tests/                        离线 HTTP 夹具
├── requirements.txt
├── THIRD_PARTY_LICENSES.txt
├── CHANGELOG.md
├── README.md · README_zh.md
└── LICENSE                       MIT
```

</details>

---

---

## 测试

```bash
python -m pytest tests -q
npm run test:browser
```

共 **729 个 Python 测试**（726 通过、3 跳过）加 **202 个浏览器测试**（190 通过、12 跳过），全部离线运行。跳过的是可选后端与真实浏览器两类用例。

真实 Chromium 的出网钉扎检查是可选项，需要 Playwright 1.48+ 与它的 Chromium：

```bash
WEB_FORAGER_REAL_BROWSER=1 node --test browser/tests/real-chromium.test.js
```

它断言：公网 HTTP 302 跳进环回或私网名字时，私网服务器一次也收不到请求；解析器在下一次连接改答案会被拒绝；HTTPS 302 在 CONNECT 这一跳被拦下。真正启动 `playwright-bridge.js` 的测试还会检查 `file://` 拒绝与环回目标拦截，并端到端验证路由请求链路的 Cookie/重定向连续性（301/302/303/307/308 及 307/308 保留 POST）、错误路径不回显 Cookie 值、目标端口白名单、显式开启 POST 后的上传上限与 1 MiB+1 上传探测、共享活动请求上限、严格隔离对 unsafe CDP 的优先级，以及严格隔离/私网冲突与非法端口配置的启动失败（本机 Playwright 1.65.0：11 通过，1 项因缺少 `openssl` 跳过）。

<details>
<summary>测试覆盖了什么</summary>

`conftest.py` 会起一个临时本地 HTTP 站点，提供 robots.txt、文章、PDF/Office 文件、订阅源、站点地图、搜索结果页、站点搜索页与多跳 surf 页面。Python 套件覆盖 robots 拒绝、抽取、表格、文档、订阅源、缓存、搜索分页与路由、分块、MCP、surf 会话、安装器行为、宿主规则与免责声明检查、共享的 `core-1` 记录，以及每一个退出码。浏览器套件用假后端与说同一套线协议的假桥，不打开浏览器也能把 CLI 跑通；它还覆盖能力声明、robots.txt 匹配、`--strict-robots` 往返、私有地址拦截、不可信内容筛查，以及基于真实页面快照的 `degraded` 与 `blocked` 路径。

</details>

CI 在每次推送到 `main`、拉取请求与版本 tag 时运行两套测试：Python 在 Ubuntu 3.10.14/3.10.15/3.12 与 Windows 3.12，浏览器模式在 Node 20/22。真实站点检查是可选项，CI 从不运行：

```bash
WEB_FORAGER_LIVE=1 WEB_FORAGER_BRIDGE="node browser/bridges/playwright-bridge.js" npm run test:live
```

---
