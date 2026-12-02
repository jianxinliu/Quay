# 待办与消息记录

> agent 维护：用户发来的每条要求先记在这里，做完打钩。做完的移到「已完成」并写清落点，
> 避免长会话把某条要求漏掉。

## 已完成

- [x] 2026-12-02（m00001）：「深挖 duckDB 的能力，增强流程分析功能」
  - 对齐结论：分两阶段；阶段1 = 流程画布分析节点扩容，阶段2 = 工作区引擎能力
    （ATTACH 联邦直查只做评估，不实现）。
  - 阶段1：画布新增 6 类节点（窗口 / 时序 / ASOF / 逆透视 / 质量 / 采样，12 → 18 类），
    前端 palette 与编辑面板、AI 生成契约、编译期与执行期测试同步。
    落点：`src/dbmcp/workflows.py`、`src/dbmcp/ai.py`、`src/dbmcp/static/workflows.js`、
    `tests/test_analysis.py`。
  - 阶段2：工作区目录/glob 直读（多文件建视图）、`SUMMARIZE` 数据画像（右键菜单 + MCP 工具）、
    Parquet/CSV 导出（导出菜单 + DuckDB `COPY … TO`）。
    落点：`src/dbmcp/analysis.py`、`src/dbmcp/service.py`、`src/dbmcp/admin/console.py`、
    `src/dbmcp/server.py`、`src/dbmcp/static/console.js`、`tests/test_analysis.py`、
    `tests/test_analysis_admin.py`。
  - 未做：DuckDB ATTACH 联邦直查（需先定远程凭证传递与失败兜底方案）。

- [x] 2026-12-02（m00721）：提交前 review + 三项收尾
  - ① 先 review：修掉 glob 单文件落表、别名替换误伤字符串、导出错误页三处。
  - ② `analysis_import_file` 开放为按需能力（MCP），guide 里补一句，测试走 `call_capability`。
  - ③ ATTACH 本地评估：PG / MySQL / SQLite 均实测通，结论与风险写进 `ANALYSIS.md` P6。
  - ④ 提交（待用户确认后执行）。

- [x] 2026-12-02：`analysis_attach`（ATTACH 联邦直查）——用户决定**先不做**。
  - 理由：连接串含密码且失败时会被 DuckDB 写进异常；postgres/mysql_scanner 需联网安装；暂无跨源场景。
  - 若将来要做，按 `ANALYSIS.md` P6 的形态：显式 `analysis_attach(workspace, project, connection, alias)`、reader 账号、READ_ONLY、别名冲突报错、异常文本自行脱敏。

- [x] 2026-12-02（m00971）：预装示例，让人打开就会用
  - 四条示例流程 + 示例工作区 + 预装 CSV/Parquet，全部文件节点取数，零配置可跑；
  - 流程列表页提示条；文档写进 CHANGELOG / HISTORY / ANALYSIS「使用」段。

## 待办 / 进行中

- （空）
