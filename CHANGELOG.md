# Changelog

本项目的所有重要变更都记录在此。格式参考 [Keep a Changelog](https://keepachangelog.com/)，
版本遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added
- **流程画布新增 6 类分析节点**（节点类型 12 → 18，全部编译为 DuckDB 视图，中间结果仍可在查询台单独预览）：
  - **窗口**：分区/排序 + 多个窗口表达式，自动补 `OVER (PARTITION BY … ORDER BY …)`；可选 `QUALIFY` 直接过滤窗口结果（取每组 TOP N 不用再套一层子查询）。
  - **时序**：按秒/分/时/日/周/月/季/年分桶（`date_trunc`）+ 可选分组维度 + 聚合表达式，出「时间 × 维度」的汇总表。
  - **ASOF**：按「最近一条不晚于当前行的记录」关联，用于行情/报价/汇率这类时点快照对流水（`ASOF JOIN` 与 `ASOF LEFT JOIN`）。
  - **逆透视**：宽表转长表（`UNPIVOT … ON … INTO NAME … VALUE …`），用来把多指标列拉成「指标名 / 指标值」两列。
  - **质量画像**：一次算多列的行数、空值数、空值率、去重基数、最小/最大值，跑完先看数据能不能用。
  - **采样**：按行数或百分比抽样（`USING SAMPLE n ROWS` / `p PERCENT (system|bernoulli)`），大表先抽一小份试跑。
- **AI 生成流程的说明补全**：提示词里原先只教了 6 类节点、JOIN 端口还是旧的 `left`/`right` 写法，现在覆盖全部 18 类节点、统一教 `in_1`/`in_2`，并写明 DuckDB 方言与 ASOF 的 ON 末条件必须是范围比较、给两条可直接照抄的示例链。
- **分析工作区：多文件直读 + 数据画像 + 结果导出**：
  - **目录 / glob 导入**：导入路径可以是目录或 `data/*.parquet` 这类通配。多个文件时建**视图**直接读（新增/替换分片立即反映，不必再导入一次）；单个文件仍物化成表（快照语义，源文件后改不影响已有结果）。混了多种文件格式会明确报错。
  - **数据画像**：查询台里对工作区表右键「数据画像（SUMMARIZE）」，一次列出每列的类型、最小/最大值、去重基数、均值、分位数、行数与空值率——先判断数据能不能用，再决定怎么分析；agent 侧对应 `analysis_summarize` 工具。
  - **导出**：分析工作区的结果可下载 Parquet（DuckDB 直接写文件，不经过服务端逐行拼装）或 CSV，单份上限 200 MB。
  - **本地文件给 agent 用**：`analysis_import_file` 开放为按需能力——agent 可以把本机导出的 CSV/Parquet/JSON 文件或整个目录读进工作区，再和库表数据一起 JOIN；单文件是快照，目录/通配是视图。

- **内置示例：装好就能点开跑**：首次启动预装四条示例流程，覆盖全部 18 类节点——
  「渠道ROI分析」（取数/过滤/JOIN/聚合/SQL）、「时序趋势与窗口」（时序分桶 + 窗口累计，带折线图）、
  「时点关联（ASOF）」（每笔成交匹配当时最近的报价）、「数据画像与宽表」（质量画像 / 逆透视 / 抽样）。
  数据源一律是预装的 CSV 与 Parquet 分片，**不依赖任何数据库连接**，新装实例零配置即可运行；
  打开后把节点改成自己的连接和 SQL 就能复用这套结构。流程列表页会提示示例已预装。
  已安装的实例升级后重启也会补装（库里一条示例都没有时安装，不影响你自己的流程）。
- **示例分析工作区**：预装 `demo` 工作区（一张按天/渠道汇总的宽表 + 一个指向 Parquet 分片的视图），
  在查询台连接下拉切过去即可试「数据画像」「导出 Parquet」，不用先自己导数据。

- **流程画布节点卡片更好认**：卡片从 180×40 加高到 180×68，多出两行信息——「这个节点是干什么的」一句话说明（如「时点关联取最近一条」「读本地数据文件/目录」）+ 最多两行的实际配置摘要；悬停也能看到说明。
- **新增三类图表**：雷达图（一行一个实体、一列一个维度，适合多维对比）、仪表盘（单值完成度，可设最大值）、双 Y 轴（柱 + 线，两个量纲同比）。
- **图表能力增强**：所有图表右上角可**一键保存为图片**、可还原缩放；类目轴支持滚轮缩放与底部拖动条（长序列友好）；新增「数值标签」开关（柱/线/饼等图形上直接标数）。

- **新增三条业务示例流程**（预装，开箱可跑）：
  - 「渠道漏斗转化」：访问 → 加购 → 下单 → 支付，逐级人数与转化率，漏斗图。
  - 「用户分层（RFM）」：已付订单按用户算最近购买/频次/金额，分四档并算占比，柱状图。
  - 「日销售波动预警」：按天汇总和前一天比，列出环比翻倍或腰斩的日子，另附趋势折线。

## [0.2.0] - 2026-11-13

本次发布的主线：流程运行在界面上留痕、数据库体检升级（记录 / 选库 / 诊断闭环）、
agent 侧新增跨调用事务草稿与按需能力发现，以及若干连接健壮性修复。

### Added
- **流程运行留痕图**：每次流程运行（agent 触发、手工、定时）完成时把当时画布上的流程图连同拓扑一起存进运行记录，运行详情页直接画出这张图、节点按结果染色（成功/失败/进行中）。以前跑完只剩一份步骤列表，图只在画布上、跑完就看不到「当时是长什么样、哪个节点出的错」。
- **AI 助手配置：连通性测试 + 模型下拉**：设置页「AI 助手」新增「测试连通性」按钮（CLI 型检查可执行文件，API 型实际请求一次模型接口）；模型名不再手输，改成从服务商拉取的模型列表里选（可下拉刷新，凭据不可用时仍允许手填）。
- **数据库体检升级**：体检弹窗改成左列菜单（报告 / AI 诊断 / 记录）三页，只能点右上角 ✕ 关闭，弹窗高度固定、翻页不跳动；每次体检落一份历史记录（可按连接回看、删除，随保留期清理）；弹窗顶栏可选要体检的库（MySQL/ClickHouse 选 schema、PostgreSQL 选数据库，留空为实例级）；AI 诊断给出的排查 SQL 可一键执行并就地看结果，也能一键送到查询台，执行结果可回喂给 AI 继续分析。
- **跨调用事务草稿**：agent 可用 `transaction` 分次暂存写 SQL、预览、丢弃或一次提交；整批只生成一张审批单，批准后在同一数据库事务内执行，失败回滚。查询台新增对应的内联事务操作和整批确认。草稿一小时过期；MySQL 为保证原子性只接受 DML。
- **按需发现 MCP 能力**：默认工具列表缩为常用入口；`list_capabilities` 列出其余能力及简介，`capability_detail` 提供完整说明和参数结构，`call_capability` 调用。原有工具仍可由已知名称直接调用；完整使用指南改为按需获取。
- **判定文案按读者选语言**：风险判定理由、审批单错误、「表不存在」、体检报告、流程/分析错误这类与 agent 共享的文案，agent 通过 MCP 看到的恒为英文，管理后台按系统设置「判定文案语言」（`text_language`，默认中文）显示；界面本身仍是中文。agent 创建的审批单落库时按后台语言存风险报告，审批页不会夹英文。

### Fixed
- 不配密码的连接连不上：配置里省略 `password`（或显式写空串）会被当成「配了一个空引用」去解析，报「未知的密钥引用格式: ''」。ClickHouse 的 `default` 用户、无 auth 的本地 Redis 实例本来就该允许无密码，现在是「空引用 = 没有密码」；管理后台的「测试连接」也不再强制 ClickHouse 填密码。裸字符串仍然报错（防止明文密码混进配置）。
- 体检弹窗在 PostgreSQL 连接上默认选错了库：拿 schema 名（如 `public`）当库名去体检，整份报告报错。现在默认跟随当前 tab 的数据库，下拉里没有的值按实例级处理。
- 体检历史按连接隔离：记录 id 是全局自增的，原来只凭 id 就能读或删别的连接的记录（两个项目有同名连接时尤其明显）。读取/删除现在必须指明连接，跨连接一律拒绝。
- 诊断结果送 AI 前先在服务端脱敏：一键「回喂 AI」的行来自查询台读路径（本就给人看真值），现在按该连接的脱敏策略处理后再拼进提示词，敏感列不会原文发给外部模型。
- 同一流程不会被两个入口同时运行：手工运行与 agent 触发的运行都经过同一道「正在运行」判断（都会写同一个 DuckDB 工作区，并发会互相覆盖数据集）；流程名不存在时也不再留下一条「运行失败」的空记录。
- 设置页的「测试连通性」「刷新模型」等即时动作按钮常驻可见：原先放在只有存在未保存改动时才浮出的操作条里，页面一打开既看不见也点不了。

### Changed
- 文档：`/mcp` 端点不做 Host 校验作为设计边界写进 SECURITY.md「不在威胁模型内」（本机进程模式下 MCP 端点只服务本机 agent，接入 `DBM_ADMIN_ALLOWED_HOSTS` 之外的网络不是设计用法），不再列为 Known Issue。

## [0.1.0] - 2026-09-26

首个发布版本。以下是相对 main 上最近一次里程碑的变更。

### Added
- **零文件首跑**：`uvx --from "db-manage-mcp[keyring]" quay serve`（或 pipx）装完直接起；配置不存在时从包内模板生成（只含一条示例 SQLite 连接，其余引擎写法作注释），登录 token 首跑生成并存进 `~/.config/db-manage-mcp/env`；源码目录里跑仍用 `config/` 与 `data/`。新增 `quay` 命令别名。
- **随包播种的示例库**：首次启动在 `data/demo/shop.sqlite3` 生成 customers / orders 两张表，示例流程「渠道ROI分析」与示例配置的 `demo/shop` 连接都指向它，新装实例上点 ▶ 就能跑通。升级的实例：示例库与成本 CSV 会补齐，但已存在的旧示例流程仍指向 `local/demo-mysql`——删掉它（且没有别的流程）后重启会按新模板重新播种，或在画布上把取数节点改成 `demo/shop`。
- **看板首屏引导**：`/admin` 落在看板；一条连接都没有时显示三步引导；从未触达过的连接显示「未探测」而不是「正常」（新增健康位 `last_ok_at`，看板数据多一个 `unprobed` 计数）。
- **通知里的一次性审批链接**（默认关，设置 `notify_action_links`）：Bark / 企微 / 飞书通知可附一个点开即批准/拒绝的链接，不用登录后台；令牌 sha256 入库、用一次即作废、随审批单过期、后台先决策则失效；`GET /admin/approvals/{id}/act` 只展示、`POST` 才决策。
- `clickhouse` 安装 extra：ClickHouse 方言不再是硬依赖，缺失时建连给出安装提示。
- 查询台：存档里引用了已删除连接的 tab，没有未保存内容的自动关掉，其余保留并在组头标「已删除」。

### Changed
- **后台内容页跟随主题**：看板 / 审批 / 审计 / 设置与查询台共用一套主题，默认深色（主题设置改为全站生效）；内容页样式改走语义 token，看板图表颜色随主题；「被挡下」系列改为蓝色（在深色底上与红色的色弱区分度不够）。
- 启动信息改为 Quay 自己的一段（版本、后台/MCP 地址、配置与数据目录、token 来源），不再打印 FastMCP 横幅，也不再跑它的 PyPI 版本自检。
- `admin.py` 拆成 `dbmcp/admin/` 包（按页面/接口分模块 + `AdminContext`），纯搬运、路由表不变。
- 给 agent 看的文本（MCP instructions、28 个工具描述与参数说明、使用指南、结果元信息与错误提示）改为英文；面向后台操作者的中文界面不变。
- `CLAUDE.md` 只保留规则、红线与模块地图；经验教训迁到 `docs/LESSONS.md`，功能日志迁到 `docs/HISTORY.md`；`AGENTS.md` 改为指向 `CLAUDE.md` 的符号链接。

### Fixed
- 查询台：双击表名（以及右键「打开表数据」/「查看 DDL」、⌘P 表名搜索、⌘+点击表名）时，
  同一连接下的同一张表已经开着就切过去，不再重复开 tab；切换时若目标 tab 所在的连接分组是
  折叠的会自动展开，避免「切过去了但看不见」。

### Added
- **数据库体检（`db_checkup` MCP 工具 + 查询台「体检」按钮）**：一次调用拿到结构化诊断报告，
  agent 不必再为「这台 DB 健康吗」多轮 SQL 摸底。指标按六个维度组织（可用性 / 容量与连接 /
  查询性能 / 锁与并发 / 复制与高可用 / 存储与维护），逐项容错：
  - **MySQL（16 项）**：服务器信息、连接占用（含被 `max_connections` 拒绝的次数）、活跃线程、
    InnoDB 缓冲池命中率与压力（wait_free）、缓冲池 vs 数据量、慢查询、全表扫描 JOIN、
    临时表落盘比例、异常断连、死锁、长查询、行锁等待、无主键表、大事务落盘（binlog_cache）、
    复制延迟、大表 TOP5
  - **PostgreSQL（16 项）**：服务器信息、连接占用、空闲事务、长查询、等待事件、缓存命中率、
    临时文件落盘、死锁、死元组膨胀、统计信息过期、未使用索引、复制延迟、复制槽健康度
    （`wal_status`）、WAL 归档失败、事务 ID 回卷风险、库大小与大表 TOP5
  - **ClickHouse（8 项）**：磁盘健康（`is_broken` / 只读 / 剩余空间）、核心指标、失败查询、
    副本同步队列（会话过期 / log_pointer 落后）、活跃 part 数、未完成 mutation、大表 TOP5
  - **SQLite（5 项）**：完整性检查、空闲页碎片、日志模式、表行数
  每项给 status（ok / info / warn / critical / unknown）、人可读的 value 与解读建议，
  `overall` 取最严重项。**整库不可达时探活先行**：先跑一条 `SELECT 1`，连不上就直接给一条
  critical 的「数据库不可达：<真实原因>」（如 `Connection refused`），不再让十几项各自刷一遍
  `OperationalError` 噪音；库恢复后点「重新体检」即测全部指标。**`unknown` 是「没测到」而非「正常」**——视图选型已尽量避开权限门槛
  （见下条），真正缺权限的项会在报告 `privileges` 里汇总成**可复制的 GRANT 语句**
  （如 `GRANT pg_monitor TO probe_reader;`），缺权限项从「大面积 unknown」降到个别项。
  管理后台查询台连接栏新增「体检」按钮，走同一套逻辑（`GET /admin/sql/checkup`）；
  报告浮层按维度分组、组内按严重度排序，顶部摘要带状态计数，缺权限时顶部横幅列出影响项与 GRANT，
  底部支持「复制报告」（导出 Markdown）与「重新体检」，Esc / 点遮罩关闭。
- **体检的权限模型重设计**：让受限只读账号也能测出大部分指标，而不是一片 unknown。
  - PG：连接占用改用 `pg_stat_activity` 的行级可见性（`count(*)`，无需 `pg_monitor`），
    复制槽用官方 `wal_status` 枚举做确定性判定，统计类视图（`pg_stat_database` /
    `pg_stat_user_tables` / `pg_stat_user_indexes` / `pg_stat_archiver`）对只读账号无限制；
    只有需要 `state` / `query` / `wait_event` 列的项（空闲事务、长查询、等待事件、复制延迟）
    才在缺 `pg_monitor` 时标 unknown 并给出 GRANT 建议。
  - MySQL：长查询与锁等待改走 `performance_schema.threads` / `data_lock_waits`，
    不再依赖 `PROCESS` 权限（该视图对任何 SELECT 用户显示全部线程）；
    `SHOW GLOBAL STATUS` 本就零权限。
  - 累计计数器（死锁、临时文件、归档失败等）先按 uptime 折算成速率再判阈值，避免「累计值看起来大」的误报。
- **MCP 工具 `sync_table`：跨连接表同步（典型场景 线上库 → 本地库）**。可同步表结构
  （同引擎用源库建表语句原文；跨引擎用 sqlglot 转写成近似 DDL，被剥掉的二级索引/自增/字符集
  在返回值 `warnings` 里列明）与数据（按 `where` / `order_by` / `limit` 取一小撮，参数化批量写入）。
  `ddl` = skip / create_if_missing / recreate，`data` = none / append / replace 正交组合，
  `dry_run=True` 可只看计划。**数据量有硬上限**（默认 1000 行，系统设置 `sync_max_rows` 默认 10000）
  ——它是拉样本数据用的，不是全量迁移工具。
  写入走审批流：新增 `kind=sync` 的审批单（审批页展示人可读的同步计划），批准后按计划**重新取数**
  执行；服务端等待 / elicitation / `wait_for_change` / 后台「批准并立即执行」与 `execute` 完全一致。
  守卫：目标不能是 prod 连接、目标须配 writer 账号、ClickHouse 只能做源、Redis 不参与。
  审计 tool 为 `sync_read`（源库，reader）与 `sync_write`（目标库，writer）。
- 系统设置 DB tab 新增「表同步单次行数上限」（`sync_max_rows`）。
- README / README.en 补多客户端 MCP 接入指南（Claude Code、Codex、Cursor、DeepSeek Harness，
  以及 Claude Desktop / VS Code Copilot / Gemini CLI / Windsurf / 通用 stdio），并同步近期能力
  （ClickHouse、审批等待、begin_session / wait_for_change / export_table、通知渠道）。
- 开源治理文件：`LICENSE`（Apache-2.0）、`NOTICE`、`SECURITY.md`、`CONTRIBUTING.md`、本 `CHANGELOG.md`。
- `pyproject.toml` 补齐发布元数据（SPDX license、classifiers、keywords、project URLs、authors）。
- 管理后台本机来源校验：`Host` 白名单（`DBM_ADMIN_ALLOWED_HOSTS` 可扩展）+ 写请求 `Origin` 同源校验。

### Security
- **C2（CSRF / DNS rebinding）**：管理后台校验 `Host`/`Origin`，非本机来源一律 403，防恶意网页经
  DNS rebinding 触达 `127.0.0.1` 后台。
- **C3（生产写二次闸门）**：查询台对 prod 环境写操作，除风险确认外须再次输入连接名匹配才放行
  （对齐 Redis 控制台）。
- **H1（确认指纹绑定）**：写操作确认时绑定被评估 SQL 的指纹，确认前后 SQL 不一致即拒，防「看 A 批 B」。

## 里程碑（0.1.0 之前的开发历史）

早期迭代未打 tag，主要里程碑（详见 `CLAUDE.md` 的「当前状态」）：

- **M1–M4**：daemon 骨架 + SecretProvider；SSH 多跳隧道 + 引擎池；风险审计 + 拒绝—重提审批流
  （change_id 放行、writer 双账号）+ 管理后台；elicitation 快捷审批 + Redis 适配 + 脱敏 + CLI 审批。
- **M6 查询台**：DataGrip 风深色 SQL IDE（Vue 3 + Monaco，无构建）——库→表→列树、多 tab、
  上下文补全、光标处执行、分页、单元格就地编辑、图表、EXPLAIN 计划树、导出、片段库。
- **分析工作台**：DuckDB 本地沙箱跨源分析 + 可视化 DAG 编排 workflow，人和 agent 都能一键重跑。
- **Redis 控制台**：对标 Medis 单开一页（库→键前缀树、类型徽章、命令窗口、命令文档面板）。
- **Agent 侧**：MCP 工具（query/execute/analysis/workflow）；输出改紧凑 TSV + 结果大小双重硬限。

[Unreleased]: https://github.com/jianxinliu/Quay/compare/v0.2.0...main
[0.2.0]: https://github.com/jianxinliu/Quay/releases/tag/v0.2.0
[0.1.0]: https://github.com/jianxinliu/Quay/releases/tag/v0.1.0
