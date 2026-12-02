"""分析工作台核心：DuckDB 工作区管理（设计见 ANALYSIS.md）。

- 每个工作区一个独立 .duckdb 文件（data/analysis/<name>.duckdb），文件系统即真相。
- 工作区内是"草稿纸"：任意 SQL（含 DDL/DML）自由执行，不需要审批——
  它不碰生产数据；**从源库取数**由 service 层走 reader + 审计 + 行数上限。
- DuckDB 连接非线程安全：每次操作短连接（connect → 用 → close），简单可靠。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .i18n import register, t

register({
    "analysis.kind_workspace": ("工作区", "workspace"),
    "analysis.kind_dataset": ("数据集", "dataset"),
    "analysis.invalid_name": (
        "{kind}名只允许字母/数字/下划线/连字符（1-64 位），实际: {name}",
        "{kind} name may only contain letters, digits, underscore, or hyphen (1-64 chars); got: {name}",
    ),
    "analysis.workspace_not_found_can_create": (
        "工作区 {workspace} 不存在，可先创建或用 import 自动创建",
        "Workspace {workspace} does not exist; create it first, or use import to create it automatically",
    ),
    "analysis.workspace_not_found": ("工作区 {workspace} 不存在", "Workspace {workspace} does not exist"),
    "analysis.no_columns_to_import": (
        "结果集没有列，无法导入",
        "The result set has no columns, so it cannot be imported",
    ),
    "analysis.file_not_found": ("文件不存在: {path}", "File not found: {path}"),
    "analysis.unsupported_file_type": (
        "不支持的文件类型 {suffix}（支持 csv/tsv/parquet/json/jsonl/xlsx）",
        "Unsupported file type {suffix} (supported: csv/tsv/parquet/json/jsonl/xlsx)",
    ),
    "analysis.excel_single_file": (
        "Excel 一次只能导入一份文件，请逐个导入",
        "Excel files must be imported one at a time",
    ),
    "analysis.excel_unavailable": (
        "读取 Excel 需要 DuckDB 的 excel 扩展，自动安装失败（首次需要联网）：{reason}",
        "Reading Excel needs DuckDB's excel extension; auto-install failed (network required "
        "the first time): {reason}",
    ),
    "analysis.dataset_not_found": ("数据集 {dataset} 不存在", "Dataset {dataset} does not exist"),
    "analysis.mixed_file_types": (
        "一批文件里混了多种格式（{suffixes}），请按格式分开导入",
        "The files mix several formats ({suffixes}); import them separately",
    ),
    "analysis.unsupported_export_format": (
        "不支持的导出格式 {format}（支持 parquet/csv）",
        "Unsupported export format {format} (supported: parquet/csv)",
    ),
    "analysis.export_too_large": (
        "导出结果 {size} 超过上限 {limit}，请先聚合或加 WHERE 缩小范围",
        "Export size {size} exceeds the limit {limit}; aggregate or filter it down first",
    ),
})

MAX_SNAPSHOT_ROWS = 500_000       # 快照行数硬上限（防拉挂源库/塞爆本地）
DEFAULT_SNAPSHOT_ROWS = 200_000   # 默认快照行数
MAX_RESULT_ROWS = 5_000           # 工作区查询默认返回上限（分页兜底仍由调用方做）
MAX_EXPORT_BYTES = 200 * 1024 * 1024  # 导出上限：数据量大该先在库里聚合，不是搬到浏览器

_NAME_RE = re.compile(r"^[a-zA-Z_][\w-]{0,63}$")

# DuckDB 原生读文件函数：按扩展名选，多个文件时同一函数接受 glob（Schema 也会合并）
_READERS = {
    ".csv": "read_csv_auto",
    ".tsv": "read_csv_auto",
    ".parquet": "read_parquet",
    ".json": "read_json_auto",
    ".jsonl": "read_json_auto",
    ".ndjson": "read_json_auto",
    ".xlsx": "read_xlsx",
}


class AnalysisError(Exception):
    """工作区操作失败。message 面向使用者/agent。"""


def _ensure_excel(con) -> None:
    """read_xlsx 依赖 DuckDB 的 excel 扩展：装好时 LOAD 只读本地文件，没装才联网 INSTALL。"""
    try:
        con.execute("LOAD excel")
        return
    except Exception:
        pass  # 未安装才会失败，走下面的 INSTALL 分支
    try:
        con.execute("INSTALL excel")
        con.execute("LOAD excel")
    except Exception as exc:  # 离线或代理拦下载时给出可读原因
        raise AnalysisError(t("analysis.excel_unavailable", reason=str(exc)[:200])) from exc


def _valid_name(name: str, kind: str) -> str:
    if not _NAME_RE.match(name or ""):
        raise AnalysisError(t("analysis.invalid_name", kind=kind, name=repr(name)))
    return name


class AnalysisStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------- 工作区 ----------

    def _path(self, workspace: str) -> Path:
        return self.root / f"{_valid_name(workspace, t('analysis.kind_workspace'))}.duckdb"

    def _connect(self, workspace: str, must_exist: bool = True):
        import duckdb  # noqa: PLC0415  惰性导入，未安装不影响其他功能

        path = self._path(workspace)
        if must_exist and not path.exists():
            raise AnalysisError(t("analysis.workspace_not_found_can_create", workspace=repr(workspace)))
        return duckdb.connect(str(path))

    def list_workspaces(self) -> list[dict]:
        out = []
        for f in sorted(self.root.glob("*.duckdb")):
            out.append({"workspace": f.stem, "size_bytes": f.stat().st_size})
        return out

    def create_workspace(self, workspace: str) -> None:
        self._connect(workspace, must_exist=False).close()

    def drop_workspace(self, workspace: str) -> None:
        path = self._path(workspace)
        if not path.exists():
            raise AnalysisError(t("analysis.workspace_not_found", workspace=repr(workspace)))
        path.unlink()
        wal = path.with_suffix(".duckdb.wal")
        if wal.exists():
            wal.unlink()

    # ---------- 数据集 ----------

    def _save_provenance(self, con, dataset: str, spec: dict) -> None:
        """记录数据集的取数配方（workflow 重跑用）。"""
        import json
        con.execute("CREATE TABLE IF NOT EXISTS __provenance (dataset VARCHAR PRIMARY KEY, spec VARCHAR)")
        con.execute("DELETE FROM __provenance WHERE dataset = ?", [dataset])
        con.execute("INSERT INTO __provenance VALUES (?, ?)", [dataset, json.dumps(spec, ensure_ascii=False)])

    def get_provenance(self, workspace: str) -> list[dict]:
        """工作区各数据集的取数配方（无记录返回空）。"""
        import json
        con = self._connect(workspace)
        try:
            try:
                rows = con.execute("SELECT dataset, spec FROM __provenance ORDER BY dataset").fetchall()
            except Exception:
                return []
            return [{"dataset": r[0], **json.loads(r[1])} for r in rows]
        finally:
            con.close()

    def list_datasets(self, workspace: str) -> list[dict]:
        """工作区内的表与视图（数据集 + 虚拟表；内部 __ 表不展示）。"""
        con = self._connect(workspace)
        try:
            rows = con.execute(
                "SELECT table_name, table_type FROM information_schema.tables"
                " WHERE table_schema = 'main' AND table_name NOT LIKE '~_~_%' ESCAPE '~'"
                " ORDER BY table_name"
            ).fetchall()
            out = []
            for name, ttype in rows:
                n = con.execute(  # noqa: S608 表名来自 information_schema
                    f'SELECT count(*) FROM "{name}"').fetchone()[0]
                out.append({"name": name, "type": "view" if "VIEW" in ttype.upper() else "table",
                            "rows": int(n)})
            return out
        finally:
            con.close()

    def import_rows(
        self, workspace: str, dataset: str, columns: list[str], rows: list[list[Any]],
        replace: bool = True, spec: dict | None = None,
    ) -> int:
        """把（service 从源库拉到的）行集落成工作区的表。列类型按前 200 行推断。"""
        _valid_name(dataset, t("analysis.kind_dataset"))
        if not columns:
            raise AnalysisError(t("analysis.no_columns_to_import"))
        con = self._connect(workspace, must_exist=False)
        try:
            types = _infer_types(columns, rows)
            cols_ddl = ", ".join(f'"{c}" {t}' for c, t in zip(columns, types, strict=True))
            if replace:
                self._drop_any(con, dataset)
            con.execute(f'CREATE TABLE "{dataset}" ({cols_ddl})')
            if rows:
                ph = ", ".join(["?"] * len(columns))
                con.executemany(f'INSERT INTO "{dataset}" VALUES ({ph})',
                                [_coerce_row(r, types) for r in rows])
            if spec:
                self._save_provenance(con, dataset, spec)
            return len(rows)
        finally:
            con.close()

    @staticmethod
    def _drop_any(con, name: str) -> None:
        """按实际类型删表/视图（同名 VIEW 上执行 DROP TABLE 会报类型错误）。"""
        row = con.execute(
            "SELECT table_type FROM information_schema.tables"
            " WHERE table_schema = 'main' AND table_name = ?", [name]).fetchone()
        if row is None:
            return
        kind = "VIEW" if "VIEW" in row[0].upper() else "TABLE"
        con.execute(f'DROP {kind} IF EXISTS "{name}"')

    @staticmethod
    def _resolve_files(path: str) -> tuple[list[Path], str]:
        """把「单个文件 / 目录 / glob」归一成（文件列表, 交给 read_* 的路径或模式）。

        目录只取其中的直接子文件，不递归子目录——分片目录按惯例是平铺的。
        """
        import glob as _glob  # noqa: PLC0415  只有导入文件时需要

        raw = str(Path(path).expanduser())
        if Path(raw).is_dir():
            pattern = str(Path(raw) / "*")
        elif any(ch in raw for ch in "*?["):
            pattern = raw
        else:
            p = Path(raw)
            if not p.is_file():
                raise AnalysisError(t("analysis.file_not_found", path=p))
            return [p], raw
        files = sorted(p for p in (Path(f) for f in _glob.glob(pattern, recursive=True))
                       if p.is_file())
        if not files:
            raise AnalysisError(t("analysis.file_not_found", path=pattern))
        return files, pattern

    def import_file(self, workspace: str, dataset: str, path: str, replace: bool = True,
                    record_spec: bool = True) -> int:
        """导入本地 CSV / Parquet / JSON —— 单个文件、一个目录或一条 glob 均可。

        单文件物化成 TABLE（快照语义：源文件之后变了不影响已有结果）；一批文件建 VIEW
        直接读——分片常会追加/替换，视图跟着文件走，也不必再拷一份。
        """
        _valid_name(dataset, t("analysis.kind_dataset"))
        files, pattern = self._resolve_files(path)
        suffixes = {f.suffix.lower() for f in files}
        if len(suffixes) > 1:
            raise AnalysisError(t("analysis.mixed_file_types",
                                  suffixes=", ".join(sorted(suffixes))))
        suffix = suffixes.pop()
        reader = _READERS.get(suffix)
        if reader is None:
            raise AnalysisError(t("analysis.unsupported_file_type", suffix=suffix))
        # 目录/通配表达的是「一组文件」：即使当前只匹配到一个，也建视图，
        # 这样后续新增的分片不用重新导入就能被读进来。
        many = len(files) > 1 or pattern != str(files[0])
        # xlsx 走扩展读取，物化成表后不依赖扩展；一次只处理一份，避免多份列不一致时静默合并
        if suffix == ".xlsx" and many:
            raise AnalysisError(t("analysis.excel_single_file"))
        target = pattern if many else str(files[0])
        con = self._connect(workspace, must_exist=False)
        try:
            if suffix == ".xlsx":
                _ensure_excel(con)
            if replace:
                self._drop_any(con, dataset)
            if many:
                # 视图要存下 SQL 文本，无法用预编译参数绑定路径 → 字面量转义单引号
                literal = target.replace("'", "''")
                con.execute(f'CREATE VIEW "{dataset}" AS SELECT * FROM {reader}(\'{literal}\')')
            else:
                con.execute(f'CREATE TABLE "{dataset}" AS SELECT * FROM {reader}(?)', [target])
            if record_spec:
                spec: dict[str, Any] = {"kind": "files" if many else "file", "path": target,
                                        "format": suffix.lstrip(".")}
                if many:
                    spec["files"] = len(files)
                self._save_provenance(con, dataset, spec)
            return int(con.execute(f'SELECT count(*) FROM "{dataset}"').fetchone()[0])
        finally:
            con.close()

    def run_sql(self, workspace: str, sql: str, max_rows: int = MAX_RESULT_ROWS) -> dict:
        """在工作区执行任意 SQL（沙箱：含 DDL/DML/建视图）。返回 columns/rows。"""
        con = self._connect(workspace)
        try:
            cur = con.execute(sql)
            columns = [d[0] for d in (cur.description or [])]
            if not columns:
                return {"columns": [], "rows": [], "row_count": 0, "truncated": False}
            fetched = cur.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            rows = [[_jsonable(v) for v in r] for r in fetched[:max_rows]]
            return {"columns": columns, "rows": rows, "row_count": len(rows),
                    "truncated": truncated}
        finally:
            con.close()

    def drop_dataset(self, workspace: str, dataset: str) -> None:
        # DuckDB 的 DROP TABLE IF EXISTS 遇到同名 VIEW 会报类型错误（IF EXISTS 不豁免），
        # 必须先查类型再按类型删
        _valid_name(dataset, t("analysis.kind_dataset"))
        con = self._connect(workspace)
        try:
            self._drop_any(con, dataset)
        finally:
            con.close()

    def get_ddl(self, workspace: str, dataset: str) -> str:
        con = self._connect(workspace)
        try:
            row = con.execute(
                "SELECT sql FROM duckdb_tables() WHERE table_name = ?"
                " UNION ALL SELECT sql FROM duckdb_views() WHERE view_name = ?",
                [dataset, dataset]).fetchone()
            return str(row[0]) if row and row[0] else "-- （无 DDL 信息）"
        finally:
            con.close()

    def describe_dataset(self, workspace: str, dataset: str) -> dict:
        con = self._connect(workspace)
        try:
            rows = con.execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
                " WHERE table_schema = 'main' AND table_name = ? ORDER BY ordinal_position",
                [dataset]).fetchall()
            if not rows:
                raise AnalysisError(t("analysis.dataset_not_found", dataset=repr(dataset)))
            return {"table": dataset, "schema": None,
                    "columns": [{"name": r[0], "type": r[1],
                                 "nullable": r[2] == "YES", "default": None, "comment": None}
                                for r in rows],
                    "indexes": [], "primary_key": []}
        finally:
            con.close()

    def _source_expr(self, target: str) -> str:
        """数据集名 → 带引号的表引用；写成查询的 → 括号包裹。

        SUMMARIZE / COPY 都接受这两种形态；引号与标识校验在这里统一做，调用方不拼 SQL。
        """
        src = (target or "").strip().rstrip(";")
        if not src:
            raise AnalysisError(t("analysis.dataset_not_found", dataset=repr(target)))
        head = re.sub(r"^[(\s]+", "", src).split(None, 1)[0].lower()
        if src.startswith("(") or head in ("select", "with", "values", "table"):
            return f"({src})"
        _valid_name(src, t("analysis.kind_dataset"))
        return f'"{src}"'

    def summarize(self, workspace: str, target: str, max_rows: int = MAX_RESULT_ROWS) -> dict:
        """SUMMARIZE 列级画像：类型、min/max、近似基数、空值率。"""
        return self.run_sql(workspace, f"SUMMARIZE {self._source_expr(target)}", max_rows)

    def export_bytes(self, workspace: str, target: str, fmt: str = "parquet") -> bytes:
        """把数据集或查询结果导出成 Parquet/CSV 字节（HTTP 下载用）。

        DuckDB 直接写文件再读回内存：结果大小有上限（MAX_EXPORT_BYTES），
        更大的结果该先在库里聚合，而不是搬到浏览器。
        """
        import os
        import tempfile

        fmt = (fmt or "parquet").lower().lstrip(".")
        if fmt not in ("parquet", "csv"):
            raise AnalysisError(t("analysis.unsupported_export_format", format=fmt))
        src = self._source_expr(target)
        copy_src = src if src.startswith("(") else f"(SELECT * FROM {src})"
        opts = "FORMAT PARQUET" if fmt == "parquet" else "FORMAT CSV, HEADER"
        con = self._connect(workspace)
        fd, tmp = tempfile.mkstemp(suffix="." + fmt)
        os.close(fd)
        try:
            con.execute(f"COPY {copy_src} TO ? ({opts})", [tmp])
            size = os.path.getsize(tmp)
            if size > MAX_EXPORT_BYTES:
                raise AnalysisError(t("analysis.export_too_large",
                                      size=f"{size / 1048576:.1f} MB",
                                      limit=f"{MAX_EXPORT_BYTES // 1048576} MB"))
            return Path(tmp).read_bytes()
        finally:
            con.close()
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _numeric_str(v: Any) -> bool:
    """DECIMAL 等类型经 _jsonable 会变成数字字符串；识别出来才能聚合（sum/avg）。"""
    if not isinstance(v, str) or not v:
        return False
    try:
        float(v)
    except ValueError:
        return False
    return True


def _infer_types(columns: list[str], rows: list[list[Any]]) -> list[str]:
    """按前 200 行推断列类型（值是 engines._jsonable 产物：int/float/bool/str/None）。"""
    types = []
    sample = rows[:200]
    for i in range(len(columns)):
        seen_int = seen_float = seen_bool = seen_str = False
        all_numeric_str = True
        for r in sample:
            v = r[i] if i < len(r) else None
            if v is None:
                continue
            if isinstance(v, bool):
                seen_bool = True
            elif isinstance(v, int):
                seen_int = True
            elif isinstance(v, float):
                seen_float = True
            else:
                seen_str = True
                if not _numeric_str(v):
                    all_numeric_str = False
        if seen_str:
            # 全是数字字符串（典型：MySQL DECIMAL → str）→ 按 DOUBLE 导入，否则无法 sum/avg
            types.append("DOUBLE" if all_numeric_str else "VARCHAR")
        elif seen_float:
            types.append("DOUBLE")
        elif seen_int:
            types.append("BIGINT")
        elif seen_bool:
            types.append("BOOLEAN")
        else:
            types.append("VARCHAR")
    return types


def _coerce_row(row: list[Any], types: list[str]) -> list[Any]:
    """按推断类型温和转换（推断样本外出现的异型值转字符串兜底，避免整批失败）。"""
    out = []
    for v, typ in zip(row, types, strict=False):
        if v is None:
            out.append(None)
        elif typ == "VARCHAR" and not isinstance(v, str):
            out.append(str(v))
        elif typ in ("BIGINT", "DOUBLE") and isinstance(v, str):
            out.append(None if v == "" else v)  # duckdb 会尝试转换，失败抛错即报给用户
        elif isinstance(v, dict):  # bytes base64 包装等复杂值
            out.append(str(v))
        else:
            out.append(v)
    return out


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)  # Decimal/date/datetime/bytes 等转字符串
