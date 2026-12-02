"""分析工作台测试：DuckDB 工作区 CRUD、快照导入、跨源 JOIN、审计留痕。"""

import sqlite3

import pytest

pytest.importorskip("duckdb")

from dbmcp.analysis import AnalysisError, AnalysisStore  # noqa: E402
from dbmcp.audit.log import AuditStore  # noqa: E402
from dbmcp.config import AppConfig  # noqa: E402
from dbmcp.service import CallerInfo, DbmService, QueryRejected  # noqa: E402

CALLER = CallerInfo(agent="pytest/1.0", session_id="s1")


@pytest.fixture
def store(tmp_path):
    return AnalysisStore(tmp_path / "analysis")


class TestStore:
    def test_import_rows_and_query(self, store):
        n = store.import_rows("ws1", "users",
                              ["id", "name", "score"],
                              [[1, "alice", 9.5], [2, "bob", None], [3, "carol", 7.0]])
        assert n == 3
        out = store.run_sql("ws1", "SELECT name FROM users WHERE score > 8")
        assert out["rows"] == [["alice"]]
        # 类型推断：id BIGINT、score DOUBLE
        info = store.describe_dataset("ws1", "users")
        types = {c["name"]: c["type"] for c in info["columns"]}
        assert types["id"] == "BIGINT" and types["score"] == "DOUBLE"

    def test_replace_dataset(self, store):
        store.import_rows("ws1", "t", ["a"], [[1]])
        store.import_rows("ws1", "t", ["b"], [[2], [3]])  # 同名替换
        out = store.run_sql("ws1", "SELECT * FROM t")
        assert out["columns"] == ["b"] and len(out["rows"]) == 2

    def test_cross_source_join_and_view(self, store):
        store.import_rows("ws1", "orders", ["uid", "amt"], [[1, 10], [1, 20], [2, 5]])
        store.import_rows("ws1", "users", ["id", "city"], [[1, "SH"], [2, "BJ"]])
        # 沙箱内自由建 VIEW（虚拟表）
        store.run_sql("ws1", "CREATE VIEW city_amt AS "
                             "SELECT u.city, sum(o.amt) AS total FROM orders o "
                             "JOIN users u ON u.id = o.uid GROUP BY u.city")
        out = store.run_sql("ws1", "SELECT * FROM city_amt ORDER BY total DESC")
        assert out["rows"] == [["SH", 30], ["BJ", 5]]
        ds = {d["name"]: d for d in store.list_datasets("ws1")}
        assert ds["city_amt"]["type"] == "view" and ds["orders"]["rows"] == 3

    def test_decimal_strings_become_double(self, store):
        """MySQL DECIMAL 经 _jsonable 变数字字符串——必须推断为 DOUBLE 才能聚合。"""
        store.import_rows("ws1", "amt", ["ch", "amount"],
                          [["a", "12.50"], ["b", "3.00"], ["a", None]])
        info = store.describe_dataset("ws1", "amt")
        types = {c["name"]: c["type"] for c in info["columns"]}
        assert types["amount"] == "DOUBLE" and types["ch"] == "VARCHAR"
        out = store.run_sql("ws1", "SELECT sum(amount) FROM amt")
        assert out["rows"][0][0] == 15.5

    def test_import_csv_file(self, store, tmp_path):
        f = tmp_path / "data.csv"
        f.write_text("id,name\n1,foo\n2,bar\n")
        n = store.import_file("ws1", "csvdata", str(f))
        assert n == 2
        out = store.run_sql("ws1", "SELECT name FROM csvdata WHERE id = 2")
        assert out["rows"] == [["bar"]]

    def test_bad_names_rejected(self, store):
        with pytest.raises(AnalysisError, match="工作区名"):
            store.create_workspace("../evil")
        with pytest.raises(AnalysisError, match="数据集名"):
            store.import_rows("ws1", "a;drop", ["x"], [[1]])

    def test_missing_workspace(self, store):
        with pytest.raises(AnalysisError, match="不存在"):
            store.run_sql("nope", "SELECT 1")

    def test_workspace_lifecycle(self, store):
        store.create_workspace("tmp")
        assert any(w["workspace"] == "tmp" for w in store.list_workspaces())
        store.drop_workspace("tmp")
        assert not any(w["workspace"] == "tmp" for w in store.list_workspaces())

    def test_drop_dataset_table_and_view(self, store):
        """drop_dataset 对表和视图都能删（DuckDB 的 DROP TABLE 遇 VIEW 会报类型错）。"""
        store.import_rows("ws1", "t", ["a"], [[1]])
        store.run_sql("ws1", "CREATE VIEW v AS SELECT * FROM t")
        store.drop_dataset("ws1", "v")   # 视图
        store.drop_dataset("ws1", "t")   # 表
        store.drop_dataset("ws1", "nope")  # 不存在 → 静默
        assert store.list_datasets("ws1") == []

    def test_get_ddl(self, store):
        store.import_rows("ws1", "t", ["a"], [[1]])
        assert "CREATE TABLE" in store.get_ddl("ws1", "t")


@pytest.fixture
def service(tmp_path):
    db_file = tmp_path / "biz.sqlite3"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);"
        "INSERT INTO users (name, age) VALUES ('alice', 30), ('bob', 25), ('carol', 41);"
    )
    conn.commit()
    conn.close()
    cfg = AppConfig.model_validate({"projects": {"demo": {"connections": {"main": {
        "engine": "sqlite", "database": str(db_file), "environment": "local",
        "policy": {"max_rows": 100},
    }}}}})
    svc = DbmService(cfg, AuditStore(tmp_path / "a.sqlite3"))
    svc.analysis = AnalysisStore(tmp_path / "analysis")
    yield svc
    svc.close()


class TestService:
    def test_import_from_connection_audited(self, service):
        out = service.analysis_import("ws1", "u", "demo", "main",
                                      "SELECT * FROM users", CALLER, limit=10)
        assert out["rows"] == 3
        # 沙箱内分析
        res = service.analysis_sql("ws1", "SELECT count(*) FROM u WHERE age > 28", CALLER)
        assert res["rows"][0][0] == 2
        # 审计：取数(query) + 导入(analysis_import) + 分析(analysis_sql)
        tools = [r["tool"] for r in service.store.recent()]
        assert "analysis_import" in tools and "analysis_sql" in tools and "query" in tools
        rec = [r for r in service.store.recent() if r["tool"] == "analysis_sql"][0]
        assert rec["project"] == "analysis" and rec["connection"] == "ws1"

    def test_import_rejects_write_sql(self, service):
        with pytest.raises(QueryRejected, match="read-only"):
            service.analysis_import("ws1", "x", "demo", "main",
                                    "DELETE FROM users", CALLER)

    def test_import_respects_limit(self, service):
        out = service.analysis_import("ws1", "u2", "demo", "main",
                                      "SELECT * FROM users", CALLER, limit=2)
        assert out["rows"] == 2 and out["truncated_to_limit"] is True

    def test_overview(self, service):
        service.analysis_import("ws1", "u", "demo", "main", "SELECT * FROM users", CALLER)
        ov = service.analysis_overview()
        ws = [w for w in ov if w["workspace"] == "ws1"][0]
        assert any(d["name"] == "u" for d in ws["datasets"])

    def test_sandbox_write_allowed_no_approval(self, service):
        """沙箱边界：工作区内 DDL/DML 自由（不需要审批），这是设计要求。"""
        service.analysis_import("ws1", "u", "demo", "main", "SELECT * FROM users", CALLER)
        service.analysis_sql("ws1", "CREATE VIEW adults AS SELECT * FROM u WHERE age >= 30", CALLER)
        service.analysis_sql("ws1", "DELETE FROM u WHERE age < 28", CALLER)  # 沙箱内 DELETE 直接执行
        assert service.analysis_sql("ws1", "SELECT count(*) FROM u", CALLER)["rows"][0][0] == 2

    def test_import_directory_builds_view_and_summarizes(self, service, tmp_path):
        """目录/glob 导入：多文件建 VIEW（跟着文件走），SUMMARIZE 一次出列级画像。"""
        import duckdb
        src = tmp_path / "parts"
        src.mkdir()
        for i in range(2):
            con = duckdb.connect()
            con.execute(f"COPY (SELECT {i} AS id, 'x' AS name) TO '{src}/p{i}.parquet'"
                        " (FORMAT PARQUET)")
            con.close()
        out = service.analysis_import_file("ws_dir", "parts", str(src), CALLER)
        assert out["rows"] == 2
        ds = {d["name"]: d for d in service.analysis.list_datasets("ws_dir")}
        assert ds["parts"]["type"] == "view"       # 多文件不物化
        assert ds["parts"]["rows"] == 2
        prov = {p["dataset"]: p for p in service.analysis.get_provenance("ws_dir")}
        assert prov["parts"]["kind"] == "files" and prov["parts"]["files"] == 2
        # 视图跟着文件走：再落一个分片，同一数据集立刻多一行
        con = duckdb.connect()
        con.execute(f"COPY (SELECT 9 AS id, 'y' AS name) TO '{src}/p2.parquet' (FORMAT PARQUET)")
        con.close()
        assert service.analysis_sql("ws_dir", "SELECT count(*) FROM parts",
                                    CALLER)["rows"][0][0] == 3
        sm = service.analysis_summarize("ws_dir", "parts", CALLER)
        assert [r[0] for r in sm["rows"]] == ["id", "name"]

    def test_import_glob_and_mixed_types(self, service, tmp_path):
        d = tmp_path / "g"
        d.mkdir()
        (d / "a.parquet").write_bytes(b"")
        (d / "b.csv").write_bytes(b"")
        with pytest.raises(Exception, match="混了多种格式|mix"):
            service.analysis_import_file("ws_g", "bad", str(d / "*"), CALLER)

    def test_import_glob_with_single_match_is_a_view(self, service, tmp_path):
        """目录/通配即使当前只匹配一个文件也建视图：后续分片来了不用重新导入。"""
        import duckdb
        d = tmp_path / "one"
        d.mkdir()
        con = duckdb.connect()
        con.execute(f"COPY (SELECT 1 AS id) TO '{(d / 'p0.parquet').as_posix()}' (FORMAT PARQUET)")
        con.close()
        assert service.analysis_import_file("ws_one", "v", str(d / "*.parquet"), CALLER)["rows"] == 1
        ov = {w["workspace"]: w for w in service.analysis_overview()}
        kinds = {x["name"]: x["type"] for x in ov["ws_one"]["datasets"]}
        assert kinds["v"] == "view"
        con = duckdb.connect()
        con.execute(f"COPY (SELECT 2 AS id) TO '{(d / 'p1.parquet').as_posix()}' (FORMAT PARQUET)")
        con.close()
        assert service.analysis_sql("ws_one", "SELECT count(*) FROM v", CALLER)["rows"][0][0] == 2

    def test_import_xlsx_reads_first_sheet(self, service, tmp_path):
        """Excel 走 DuckDB excel 扩展读第一个 sheet，物化成表（后续查询不再依赖扩展）。"""
        from openpyxl import Workbook
        book = Workbook()
        first = book.active
        first.title = "orders"
        first.append(["uid", "channel", "amount"])
        first.append([1, "app", 10.5])
        first.append([2, "web", 20])
        book.create_sheet("meta").append(["k", "v"])
        path = tmp_path / "report.xlsx"
        book.save(path)

        out = service.analysis_import_file("ws_xlsx", "orders", str(path), CALLER)
        assert out["rows"] == 2
        ds = {d["name"]: d for d in service.analysis.list_datasets("ws_xlsx")}
        assert ds["orders"]["type"] == "table"
        head = service.analysis_sql("ws_xlsx", "SELECT * FROM orders", CALLER)
        assert head["columns"] == ["uid", "channel", "amount"]
        prov = {q["dataset"]: q for q in service.analysis.get_provenance("ws_xlsx")}
        assert prov["orders"]["format"] == "xlsx" and prov["orders"]["kind"] == "file"
        # 物化后无需 excel 扩展也能查
        got = service.analysis_sql("ws_xlsx", "SELECT channel FROM orders ORDER BY uid", CALLER)
        assert got["rows"] == [["app"], ["web"]]

    def test_import_xlsx_rejects_multiple_files(self, service, tmp_path):
        """xlsx 一次只导一份：多份列不一致时静默合并会埋错，直接拒绝。"""
        from openpyxl import Workbook
        d = tmp_path / "books"
        d.mkdir()
        for i in range(2):
            book = Workbook()
            book.active.append(["id"])
            book.active.append([i])
            book.save(d / f"b{i}.xlsx")
        import pytest
        with pytest.raises(Exception) as exc:
            service.analysis_import_file("ws_xlsx2", "books", str(d), CALLER)
        assert "Excel" in str(exc.value) or "xlsx" in str(exc.value).lower()

    def test_export_parquet_and_csv(self, service, tmp_path):
        import duckdb
        service.analysis_import("ws_exp", "u", "demo", "main", "SELECT * FROM users", CALLER)
        data, name = service.analysis_export("ws_exp", "u", "parquet", CALLER)
        assert name.endswith(".parquet")
        f = tmp_path / "out.parquet"
        f.write_bytes(data)
        con = duckdb.connect()
        assert con.execute("SELECT count(*) FROM read_parquet(?)",
                           [str(f)]).fetchone()[0] == 3
        con.close()
        csv, name2 = service.analysis_export(
            "ws_exp", "SELECT name FROM u ORDER BY name", "csv", CALLER)
        assert name2.endswith(".csv")
        lines = csv.decode().splitlines()
        assert lines[0] == "name" and lines[1] == "alice"

    def test_export_rejects_unknown_format(self, service):
        service.analysis_import("ws_exp2", "u", "demo", "main", "SELECT * FROM users", CALLER)
        with pytest.raises(Exception, match="parquet/csv"):
            service.analysis_export("ws_exp2", "u", "xlsx", CALLER)

    @pytest.mark.anyio
    async def test_file_import_reachable_as_agent_capability(self, service, tmp_path):
        """文件导入对 agent 走按需能力：list_capabilities 能看到，call_capability 能调。"""
        from fastmcp import Client

        from dbmcp.server import build_mcp

        d = tmp_path / "cap"
        d.mkdir()
        (d / "part.csv").write_text("id,name\n1,alice\n2,bob\n", encoding="utf-8")
        async with Client(build_mcp(service)) as client:
            catalog = (await client.call_tool("list_capabilities", {})).data
            assert any(item["name"] == "analysis_import_file" for item in catalog)
            out = (await client.call_tool("call_capability", {
                "name": "analysis_import_file",
                "arguments": {"workspace": "ws_cap", "dataset": "part", "path": str(d)},
            })).data
            assert out["rows"] == 2
        # 目录形态落成视图，可被后续 SQL 直接查
        assert service.analysis_sql("ws_cap", "SELECT count(*) FROM part", CALLER)["rows"][0][0] == 2


class TestWorkflow:
    @pytest.fixture
    def svc_wf(self, service, tmp_path):
        from dbmcp.workflows import WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        return service

    def test_split_statements(self):
        from dbmcp.workflows import split_statements
        out = split_statements("SELECT 1; -- c;\nSELECT 'a;b'; CREATE VIEW v AS SELECT 2")
        assert len(out) == 3 and out[1].endswith("SELECT 'a;b'")  # 语句携带前导注释

    def test_save_run_rerun(self, svc_wf):
        svc = svc_wf
        # 导入(自动记 provenance)→ 保存 workflow(脚本两步)
        svc.analysis_import("ws1", "u", "demo", "main", "SELECT * FROM users", CALLER, limit=10)
        wf = svc.workflow_save("adults", "ws1",
                               "CREATE OR REPLACE VIEW grown AS SELECT * FROM u WHERE age >= 30;"
                               "SELECT count(*) AS n FROM grown", CALLER)
        assert wf["sources"][0]["dataset"] == "u" and wf["sources"][0]["kind"] == "connection"
        # 重跑:重拉 + 逐步执行,输出为最后的 SELECT
        out = svc.workflow_run("adults", CALLER)
        assert out["ok"] is True
        assert out["steps"][0]["step"].startswith("Import u") and out["steps"][0]["rows"] == 3
        assert out["output"]["rows"][0][0] == 2
        # 源数据变化后重跑结果随之更新(模拟:直接改工作区数据不行——改源库)
        import sqlite3
        db = svc.config.get_connection("demo", "main").database
        c = sqlite3.connect(db); c.execute("INSERT INTO users (name, age) VALUES ('dave', 50)"); c.commit(); c.close()
        out2 = svc.workflow_run("adults", CALLER)
        assert out2["output"]["rows"][0][0] == 3  # 重拉后 3 个成年人

    def test_run_stops_on_failed_step(self, svc_wf):
        svc = svc_wf
        svc.analysis_import("ws1", "u", "demo", "main", "SELECT * FROM users", CALLER)
        svc.workflow_save("bad", "ws1", "SELECT * FROM not_exist; SELECT 1", CALLER)
        out = svc.workflow_run("bad", CALLER)
        assert out["ok"] is False
        failed = [s for s in out["steps"] if not s["ok"]]
        assert failed and "not_exist" in failed[0]["step"]

    def test_chart_config_roundtrip(self, svc_wf):
        """图表配置随 workflow 保存/读取（P3 可视化）；不传则为 None；老库自动加列。"""
        svc = svc_wf
        svc.analysis_import("ws1", "u", "demo", "main", "SELECT * FROM users", CALLER)
        chart = {"type": "bar", "x": "name", "y": "age", "agg": "sum", "view": "chart"}
        wf = svc.workflow_save("viz", "ws1", "SELECT name, age FROM u", CALLER, chart=chart)
        assert wf["chart"] == chart
        assert svc.workflows.get("viz").chart == chart
        # 覆盖保存可清掉图表配置
        wf2 = svc.workflow_save("viz", "ws1", "SELECT name, age FROM u", CALLER)
        assert wf2["chart"] is None

    def test_chart_column_migration(self, tmp_path):
        """老版本建的表（无 chart 列）打开时自动 ALTER 补列。"""
        import sqlite3 as s3
        db = tmp_path / "old.sqlite3"
        conn = s3.connect(db)
        conn.execute("CREATE TABLE analysis_workflow (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                     " name TEXT NOT NULL UNIQUE, workspace TEXT NOT NULL, script TEXT NOT NULL,"
                     " sources TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL,"
                     " updated_at TEXT NOT NULL)")
        conn.execute("INSERT INTO analysis_workflow (name, workspace, script, sources,"
                     " created_at, updated_at) VALUES ('old', 'ws', 'SELECT 1', '[]', 't', 't')")
        conn.commit()
        conn.close()
        from dbmcp.workflows import WorkflowStore
        store = WorkflowStore(db)
        assert store.get("old").chart is None
        assert store.save("old", "ws", "SELECT 1", [], {"type": "pie"}).chart == {"type": "pie"}

    def test_list_delete(self, svc_wf):
        svc = svc_wf
        svc.analysis_import("ws1", "u", "demo", "main", "SELECT 1 AS x", CALLER)
        svc.workflow_save("w1", "ws1", "SELECT 1", CALLER)
        assert any(w["name"] == "w1" for w in svc.workflow_list())
        svc.workflow_delete("w1")
        assert not any(w["name"] == "w1" for w in svc.workflow_list())


def _node(nid, typ, name, **cfg):
    return {"id": nid, "type": typ, "name": name, "x": 0, "y": 0, "cfg": cfg}


class TestGraph:
    """DAG 画布：编译器 + 图 workflow 运行。"""

    def test_compile_linear(self):
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("a", "source", "orders", conn="demo/main", sql="SELECT * FROM users"),
                _node("b", "filter", "adults", where="age >= 30"),
                _node("c", "aggregate", "stats", group="name", aggs="count(*) AS n"),
                _node("d", "output", "out", order_by="n DESC", limit=100)],
             "edges": [{"from": "a", "to": "b", "port": "in"},
                       {"from": "b", "to": "c", "port": "in"},
                       {"from": "c", "to": "d", "port": "in"}]}
        plan = compile_graph(g)
        assert plan["sources"][0]["dataset"] == "orders" and plan["sources"][0]["node"] == "a"
        assert 'VIEW "adults" AS SELECT * FROM "orders" WHERE age >= 30' in plan["steps"][0]["sql"]
        assert "GROUP BY name" in plan["steps"][1]["sql"]
        assert plan["steps"][2]["sql"] == 'SELECT * FROM "stats" ORDER BY n DESC LIMIT 100'

    def test_compile_join_two_way_legacy_ports(self):
        """老图端口 left/right 兼容为 in_1/in_2；老 cfg 的 l./r. 别名也翻译为 a./b."""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("a", "source", "o", conn="p/c", sql="SELECT 1"),
                _node("b", "source", "u", conn="p/c", sql="SELECT 1"),
                _node("j", "join", "ou", kind="LEFT", on="l.uid = r.id")],
             "edges": [{"from": "a", "to": "j", "port": "left"},
                       {"from": "b", "to": "j", "port": "right"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert 'FROM "o" a LEFT JOIN "u" b ON (a.uid = b.id)' in sql

    def test_compile_join_keeps_string_literals_verbatim(self):
        """别名翻译只动标识符：`'r.x'` 这类字面量不能被改成 `'b.x'`。"""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("a", "source", "o", conn="p/c", sql="SELECT 1"),
                _node("b", "source", "u", conn="p/c", sql="SELECT 1"),
                _node("j", "join", "ou", kind="LEFT",
                      on="l.uid = r.id AND r.note <> 'r.x'")],
             "edges": [{"from": "a", "to": "j", "port": "left"},
                       {"from": "b", "to": "j", "port": "right"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert "a.uid = b.id AND b.note <> 'r.x'" in sql

    def test_compile_join_two_way_new_ports(self):
        """新格式 in_1/in_2 端口 + a/b 别名。"""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("a", "source", "o", conn="p/c", sql="SELECT 1"),
                _node("b", "source", "u", conn="p/c", sql="SELECT 1"),
                _node("j", "join", "ou", kind="INNER", on="a.uid = b.id")],
             "edges": [{"from": "a", "to": "j", "port": "in_1"},
                       {"from": "b", "to": "j", "port": "in_2"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert 'FROM "o" a INNER JOIN "u" b ON (a.uid = b.id)' in sql

    def test_compile_join_three_way(self):
        """3 路 JOIN：别名 a/b/c；中间 JOIN 用 ON TRUE 占位，用户整段 ON 放最后
        （DuckDB/标准 SQL 要求每个 JOIN 各带 ON 子句，本工程用整段 ON 语义等价）。"""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("s1", "source", "orders", conn="p/c", sql="SELECT 1"),
                _node("s2", "source", "users", conn="p/c", sql="SELECT 1"),
                _node("s3", "source", "goods", conn="p/c", sql="SELECT 1"),
                _node("j", "join", "j3", kind="INNER",
                      on="a.uid=b.id AND a.gid=c.id",
                      select="a.oid, b.name, c.title")],
             "edges": [{"from": "s1", "to": "j", "port": "in_1"},
                       {"from": "s2", "to": "j", "port": "in_2"},
                       {"from": "s3", "to": "j", "port": "in_3"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert ('SELECT a.oid, b.name, c.title FROM "orders" a INNER JOIN "users" b ON TRUE'
                ' INNER JOIN "goods" c ON (a.uid=b.id AND a.gid=c.id)') in sql

    def test_compile_join_port_order_matters(self):
        """端口序号决定 JOIN 顺序：in_2 早于 in_3 出现在 SQL 中，即使 edge 定义顺序反了。"""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("s1", "source", "t1", conn="p/c", sql="SELECT 1"),
                _node("s2", "source", "t2", conn="p/c", sql="SELECT 1"),
                _node("s3", "source", "t3", conn="p/c", sql="SELECT 1"),
                _node("j", "join", "jj", on="a.x=b.x AND b.y=c.y")],
             "edges": [{"from": "s3", "to": "j", "port": "in_3"},
                       {"from": "s1", "to": "j", "port": "in_1"},
                       {"from": "s2", "to": "j", "port": "in_2"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        # a=t1, b=t2, c=t3
        assert 'FROM "t1" a' in sql
        assert '"t2" b' in sql
        assert '"t3" c' in sql
        # b 出现在 c 之前
        assert sql.index('"t2" b') < sql.index('"t3" c')

    def test_compile_join_default_select_n_way(self):
        """N 路 JOIN 未指定 SELECT 时默认展开 a.*, b.*, c.*..."""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("s1", "source", "t1", conn="p/c", sql="SELECT 1"),
                _node("s2", "source", "t2", conn="p/c", sql="SELECT 1"),
                _node("s3", "source", "t3", conn="p/c", sql="SELECT 1"),
                _node("j", "join", "jj", on="a.x=b.x AND b.y=c.y")],
             "edges": [{"from": "s1", "to": "j", "port": "in_1"},
                       {"from": "s2", "to": "j", "port": "in_2"},
                       {"from": "s3", "to": "j", "port": "in_3"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert 'SELECT a.*, b.*, c.*' in sql

    def test_compile_multi_output(self):
        """多个 output 节点各自编译一条终点 SQL，共享上游；output_sql 取第一个。"""
        from dbmcp.workflows import compile_graph
        g = {"nodes": [
                _node("s", "source", "orders", conn="p/c", sql="SELECT 1"),
                _node("o1", "output", "top10", order_by="amt DESC", limit=10),
                _node("o2", "output", "bottom10", order_by="amt ASC", limit=10)],
             "edges": [{"from": "s", "to": "o1", "port": "in"},
                       {"from": "s", "to": "o2", "port": "in"}]}
        plan = compile_graph(g)
        # steps 里两个 output 都有
        output_steps = [s for s in plan["steps"] if s["node"] in ("o1", "o2")]
        assert len(output_steps) == 2
        assert {s["name"] for s in output_steps} == {"top10", "bottom10"}
        # 每个 output 独立 SQL
        top_sql = next(s["sql"] for s in output_steps if s["name"] == "top10")
        bot_sql = next(s["sql"] for s in output_steps if s["name"] == "bottom10")
        assert "ORDER BY amt DESC" in top_sql
        assert "ORDER BY amt ASC" in bot_sql
        # output_sql = 第一个 output（拓扑序里 o1 先出）
        assert plan["output_sql"] == top_sql

    def test_compile_stats_nodes(self):
        """五个统计节点（describe/distinct/percentile/correlate/pivot）都能编译成 DuckDB SQL。"""
        from dbmcp.workflows import compile_graph

        def _single(node_kind: str, **cfg):
            g = {"nodes": [
                _node("a", "source", "t", conn="p/c", sql="SELECT * FROM t"),
                _node("b", node_kind, "out", **cfg)],
                 "edges": [{"from": "a", "to": "b", "port": "in"}]}
            return compile_graph(g)["steps"][0]["sql"]

        # describe：UNION ALL 每列一行，含 n/nulls/min/max/avg/std/q25/q50/q75
        sql = _single("describe", cols="a, b")
        assert 'UNION ALL' in sql
        assert '"a"' in sql and '"b"' in sql
        assert 'quantile_cont' in sql and 'AS q25' in sql and 'AS q75' in sql
        assert 'AS avg' in sql and 'AS std' in sql and 'AS nulls' in sql

        # distinct
        sql = _single("distinct")
        assert "SELECT DISTINCT *" in sql
        sql = _single("distinct", cols="id, name")
        assert "SELECT DISTINCT" in sql and '"id"' in sql and '"name"' in sql

        # percentile：quantile_cont 展开为 p25/p50/p75/p95
        sql = _single("percentile", col="amount", quantiles="0.25,0.5,0.75,0.95")
        assert "quantile_cont" in sql and "AS p25" in sql and "AS p95" in sql
        # 带 group
        sql = _single("percentile", col="amount", quantiles="0.5", group="channel")
        assert "GROUP BY channel" in sql and "AS p50" in sql

        # correlate：两两 corr()
        sql = _single("correlate", cols="a, b, c")
        # 应有 3 对：a__b、a__c、b__c
        assert "corr(" in sql
        assert 'AS "a__b"' in sql and 'AS "a__c"' in sql and 'AS "b__c"' in sql

        # pivot（DuckDB 语法，动态列 → 只能 CREATE TABLE 不能 CREATE VIEW）
        sql = _single("pivot", on="channel", using="sum(amount)", group="day")
        assert "PIVOT" in sql and "ON channel" in sql and "USING sum(amount)" in sql
        assert "GROUP BY day" in sql and "CREATE OR REPLACE TABLE" in sql

    def test_compile_stats_node_errors(self):
        """统计节点参数缺失时的清晰报错。"""
        from dbmcp.workflows import WorkflowError, compile_graph

        def _fail(node_kind: str, msg: str, **cfg):
            g = {"nodes": [
                _node("a", "source", "t", conn="p/c", sql="SELECT * FROM t"),
                _node("b", node_kind, "out", **cfg)],
                 "edges": [{"from": "a", "to": "b", "port": "in"}]}
            with pytest.raises(WorkflowError, match=msg):
                compile_graph(g)

        _fail("describe", "需要指定要统计的列")                     # cols 必填
        _fail("percentile", "缺少目标列")                            # col 必填
        _fail("percentile", "quantiles 无效", col="x", quantiles="abc")
        _fail("correlate", "至少需要 2 列")                          # cols 至少 2 个
        _fail("correlate", "至少需要 2 列", cols="only_one")
        _fail("pivot", "缺少 on")                                    # on 必填
        _fail("pivot", "缺少 on", on="channel")                      # using 必填

    def test_compile_advanced_nodes(self):
        """六个高级分析节点（window/timeseries/asof_join/unpivot/quality/sample）的编译产物。"""
        from dbmcp.workflows import compile_graph

        def _single(node_kind: str, **cfg):
            g = {"nodes": [
                _node("a", "source", "t", conn="p/c", sql="SELECT * FROM t"),
                _node("b", node_kind, "out", **cfg)],
                 "edges": [{"from": "a", "to": "b", "port": "in"}]}
            return compile_graph(g)["steps"][0]["sql"]

        # window：exprs 每行一个表达式，系统拼 OVER；qualify 直接过滤窗口结果
        sql = _single("window", partition="sym", order_by="ts",
                      exprs="row_number() AS rn\nsum(qty) AS qty_sum",
                      qualify="rn = 1")
        assert 'row_number() OVER (PARTITION BY sym ORDER BY ts) AS "rn"' in sql
        assert 'sum(qty) OVER (PARTITION BY sym ORDER BY ts) AS "qty_sum"' in sql
        assert "QUALIFY rn = 1" in sql
        # 无 partition/order_by 时退化为 OVER ()；无别名自动 win_N；无 qualify 不追加
        sql = _single("window", exprs="row_number()")
        assert 'row_number() OVER () AS "win_1"' in sql
        assert "QUALIFY" not in sql

        # timeseries：date_trunc 分桶 + 可选维度 + 聚合，GROUP BY 用表达式（不用序号）
        sql = _single("timeseries", time_col="ts", grain="month", group="sym",
                      aggs="sum(qty) AS qty")
        assert 'date_trunc(\'month\', "ts") AS "ts"' in sql
        assert 'GROUP BY date_trunc(\'month\', "ts"), sym' in sql
        assert "ORDER BY 1" in sql

        # asof_join：INNER/LEFT 两种 JOIN 关键字；老 l./r. 别名翻译为 a./b.
        g = {"nodes": [
                _node("l", "source", "trades", conn="p/c", sql="SELECT 1"),
                _node("r", "source", "quotes", conn="p/c", sql="SELECT 1"),
                _node("j", "asof_join", "aligned", kind="LEFT",
                      on="l.sym = r.sym AND l.ts >= r.ts",
                      select="l.id, r.bid")],
             "edges": [{"from": "l", "to": "j", "port": "in_1"},
                       {"from": "r", "to": "j", "port": "in_2"}]}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert ('FROM "trades" a ASOF LEFT JOIN "quotes" b '
                'ON (a.sym = b.sym AND a.ts >= b.ts)') in sql
        assert sql.startswith('CREATE OR REPLACE VIEW "aligned" AS SELECT a.id, b.bid')
        # 默认 INNER + a.*, b.*
        g["nodes"][2]["cfg"] = {"on": "a.sym = b.sym AND a.ts >= b.ts"}
        sql = compile_graph(g)["steps"][0]["sql"]
        assert 'ASOF JOIN "quotes" b' in sql and " ASOF LEFT JOIN" not in sql
        assert "SELECT a.*, b.*" in sql

        # unpivot：可进 VIEW，列名过标识符校验
        sql = _single("unpivot", cols="q1, q2", name_col="quarter", value_col="amount")
        assert ('UNPIVOT (SELECT * FROM "t") ON "q1", "q2" '
                'INTO NAME "quarter" VALUE "amount"') in sql

        # quality：每列 UNION ALL 一行画像
        sql = _single("quality", cols="a, b")
        assert sql.count("UNION ALL") == 1
        assert 'typeof(min("a"))' in sql
        assert "AS nulls" in sql and "AS null_pct" in sql and "AS distinct_count" in sql

        # sample：rows / percent（percent 默认 system，可切 bernoulli）
        assert 'USING SAMPLE 100 ROWS' in _single("sample", mode="rows", value=100)
        assert ('USING SAMPLE 12.5 PERCENT (bernoulli)'
                in _single("sample", mode="percent", value="12.5", method="bernoulli"))
        assert ('USING SAMPLE 10 PERCENT (system)'
                in _single("sample", mode="percent", value=10))

    def test_advanced_nodes_execute_in_duckdb(self):
        """把编译产物交给真实 DuckDB 跑一遍：验证语义，而不只是语法。"""
        duckdb = pytest.importorskip("duckdb")
        from dbmcp.workflows import compile_graph

        con = duckdb.connect()
        con.execute("CREATE TABLE trades(id INT, sym VARCHAR, ts TIMESTAMP, px DOUBLE, qty INT)")
        con.execute("""INSERT INTO trades VALUES
            (1,'A','2026-01-01 10:00:00',10.0,5), (2,'A','2026-01-02 10:00:00',11.0,7),
            (3,'B','2026-01-01 12:00:00',20.0,3), (4,'B','2026-01-05 12:00:00',21.5,9)""")
        con.execute("CREATE TABLE quotes(sym VARCHAR, ts TIMESTAMP, bid DOUBLE)")
        con.execute("""INSERT INTO quotes VALUES
            ('A','2026-01-01 00:00:00',9.5), ('A','2026-01-02 00:00:00',10.8),
            ('B','2026-01-01 00:00:00',19.0), ('B','2026-01-04 00:00:00',21.0)""")
        # 编译产物的 source 节点名就是下游 FROM 的视图名，这里对应到本地表
        con.execute('CREATE VIEW "v_trades" AS SELECT * FROM trades')
        con.execute('CREATE VIEW "v_quotes" AS SELECT * FROM quotes')

        def _src(nid: str, name: str, table: str) -> dict:
            return _node(nid, "source", name, conn="p/c", sql=f"SELECT * FROM {table}")

        graphs = [
            {"nodes": [_src("s", "v_trades", "trades"),
                       _node("w", "window", "ranked", partition="sym", order_by="ts",
                             exprs="row_number() AS rn", qualify="rn = 1")],
             "edges": [{"from": "s", "to": "w", "port": "in"}]},
            {"nodes": [_src("s", "v_trades", "trades"),
                       _node("t", "timeseries", "daily", time_col="ts", grain="day",
                             group="sym", aggs="sum(qty) AS qty")],
             "edges": [{"from": "s", "to": "t", "port": "in"}]},
            {"nodes": [_src("l", "v_trades", "trades"), _src("r", "v_quotes", "quotes"),
                       _node("j", "asof_join", "aligned", kind="LEFT",
                             on="l.sym = r.sym AND l.ts >= r.ts",
                             select="l.id, l.sym, r.bid")],
             "edges": [{"from": "l", "to": "j", "port": "in_1"},
                       {"from": "r", "to": "j", "port": "in_2"}]},
            {"nodes": [_src("s", "v_trades", "trades"),
                       _node("u", "unpivot", "long", cols="px, qty",
                             name_col="metric", value_col="val")],
             "edges": [{"from": "s", "to": "u", "port": "in"}]},
            {"nodes": [_src("s", "v_trades", "trades"),
                       _node("q", "quality", "profile", cols="sym, px")],
             "edges": [{"from": "s", "to": "q", "port": "in"}]},
            {"nodes": [_src("s", "v_trades", "trades"),
                       _node("p", "sample", "small", mode="rows", value=2)],
             "edges": [{"from": "s", "to": "p", "port": "in"}]},
        ]
        for g in graphs:
            plan = compile_graph(g)
            # 「预览」尾步是 SELECT，执行无副作用，一起跑
            for step in plan["steps"]:
                con.execute(step["sql"])

        # window + QUALIFY：每组只剩排行第一的行
        rows = con.execute('SELECT id, rn FROM "ranked" ORDER BY id').fetchall()
        assert rows == [(1, 1), (3, 1)]
        # timeseries：按天分桶后 A 的两天各一行
        rows = con.execute('SELECT sym, qty FROM "daily" WHERE sym = \'A\' ORDER BY qty').fetchall()
        assert rows == [("A", 5), ("A", 7)]
        # asof：每条交易匹配「当时最新」的报价（而不是未来报价）
        rows = con.execute('SELECT id, bid FROM "aligned" ORDER BY id').fetchall()
        assert rows == [(1, 9.5), (2, 10.8), (3, 19.0), (4, 21.0)]
        # unpivot：宽表 2 列 → 长表 2 倍行数
        assert con.execute('SELECT count(*) FROM "long"').fetchone()[0] == 8
        assert sorted(r[0] for r in con.execute('SELECT DISTINCT metric FROM "long"').fetchall()) \
            == ["px", "qty"]
        # quality：每列一行
        rows = con.execute('SELECT column_name, rows, nulls FROM "profile" ORDER BY column_name').fetchall()
        assert rows == [("px", 4, 0), ("sym", 4, 0)]
        # sample：行数采样精确可控
        assert con.execute('SELECT count(*) FROM "small"').fetchone()[0] == 2
        con.close()

    def test_compile_advanced_node_errors(self):
        """高级分析节点参数缺失/非法时的清晰报错。"""
        from dbmcp.workflows import WorkflowError, compile_graph

        def _fail(node_kind: str, msg: str, **cfg):
            g = {"nodes": [
                _node("a", "source", "t", conn="p/c", sql="SELECT * FROM t"),
                _node("b", node_kind, "out", **cfg)],
                 "edges": [{"from": "a", "to": "b", "port": "in"}]}
            with pytest.raises(WorkflowError, match=msg):
                compile_graph(g)

        _fail("window", "缺少窗口表达式")
        _fail("timeseries", "缺少时间列", grain="day", aggs="sum(x)")
        _fail("timeseries", "粒度", time_col="ts", grain="fortnight", aggs="sum(x)")
        _fail("timeseries", "缺少聚合表达式", time_col="ts", grain="day")
        _fail("unpivot", "缺少要展开的列")
        _fail("unpivot", "不是合法标识符", cols="q1", name_col="bad name")
        _fail("quality", "需要指定要检查的列")
        _fail("sample", "采样量无效")                          # 缺 value
        _fail("sample", "采样量无效", mode="rows", value="abc")
        _fail("sample", "采样量无效", mode="rows", value=0)
        _fail("sample", "采样量无效", mode="percent", value=101)

        # asof_join 的三类错误（输入数、ON、kind）
        def _asof(msg: str, cfg: dict, ports: int):
            nodes = [_node("l", "source", "a", conn="p/c", sql="SELECT 1"),
                     _node("r", "source", "b", conn="p/c", sql="SELECT 1"),
                     _node("j", "asof_join", "jj", **cfg)]
            edges = [{"from": "l", "to": "j", "port": "in_1"}]
            if ports > 1:
                edges.append({"from": "r", "to": "j", "port": "in_2"})
            with pytest.raises(WorkflowError, match=msg):
                compile_graph({"nodes": nodes, "edges": edges})

        _asof("需要恰好两个输入", {"on": "a.x = b.x"}, 1)
        _asof("缺少 ON 条件", {"kind": "LEFT"}, 2)
        _asof("不支持", {"kind": "OUTER", "on": "a.x = b.x"}, 2)

    def test_compile_errors(self):
        from dbmcp.workflows import WorkflowError, compile_graph
        with pytest.raises(WorkflowError, match="为空"):
            compile_graph({"nodes": [], "edges": []})
        with pytest.raises(WorkflowError, match="不合法"):
            compile_graph({"nodes": [_node("a", "filter", "1bad", where="x")], "edges": []})
        with pytest.raises(WorkflowError, match="缺少输入"):
            compile_graph({"nodes": [_node("a", "filter", "f", where="x")], "edges": []})
        with pytest.raises(WorkflowError, match="至少需要两个输入"):
            compile_graph({"nodes": [_node("a", "source", "s", conn="p/c", sql="SELECT 1"),
                                     _node("j", "join", "jj", on="a.x=b.x")],
                           "edges": [{"from": "a", "to": "j", "port": "in_1"}]})
        with pytest.raises(WorkflowError, match="缺少 ON"):
            compile_graph({"nodes": [_node("s1", "source", "t1", conn="p/c", sql="SELECT 1"),
                                     _node("s2", "source", "t2", conn="p/c", sql="SELECT 1"),
                                     _node("j", "join", "jj")],
                           "edges": [{"from": "s1", "to": "j", "port": "in_1"},
                                     {"from": "s2", "to": "j", "port": "in_2"}]})
        with pytest.raises(WorkflowError, match="存在环"):
            compile_graph({"nodes": [_node("a", "filter", "f1", where="x"),
                                     _node("b", "filter", "f2", where="y")],
                           "edges": [{"from": "a", "to": "b", "port": "in"},
                                     {"from": "b", "to": "a", "port": "in"}]})

    def test_graph_workflow_end_to_end(self, service, tmp_path):
        from dbmcp.workflows import WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [
                _node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("b", "filter", "adults", where="age >= 30"),
                _node("c", "aggregate", "stats", group="", aggs="count(*) AS n"),
                _node("d", "output", "out")],
             "edges": [{"from": "a", "to": "b", "port": "in"},
                       {"from": "b", "to": "c", "port": "in"},
                       {"from": "c", "to": "d", "port": "in"}]}
        wf = service.workflow_save("dag", "ws1", "", CALLER, graph=g)
        assert wf["graph"]["nodes"][0]["name"] == "u"
        assert wf["sources"][0]["dataset"] == "u"  # 配方来自图的 source 节点
        out = service.workflow_run("dag", CALLER)
        assert out["ok"] is True
        assert out["output"]["rows"][0][0] == 2  # alice/carol ≥ 30
        by_node = {s.get("node"): s for s in out["steps"]}
        assert by_node["a"]["ok"] and by_node["b"]["ok"] and by_node["d"]["ok"]
        # 中间节点是工作区里的视图，可单独预览
        prev = service.analysis_sql("ws1", "SELECT count(*) FROM adults", CALLER)
        assert prev["rows"][0][0] == 2

    def test_advanced_nodes_end_to_end_in_workspace(self, service, tmp_path):
        """6 类新节点不只要编译对：要在工作区里落成视图、跑出结果、能单独预览。

        sqlite 的 users 没有时间列，用 datetime() 造文本时间再由 sql 节点 CAST 成
        TIMESTAMP —— DuckDB 的 date_trunc 不做 VARCHAR 隐式转换。
        """
        from dbmcp.workflows import WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [
                _node("a", "source", "raw", conn="demo/main",
                      sql="SELECT id, name, age, datetime('2026-01-01', '+' || id || ' days') AS ts_raw "
                          "FROM users"),
                _node("t", "sql", "typed",
                      sql="SELECT id, name, age, CAST(ts_raw AS TIMESTAMP) AS ts FROM raw"),
                _node("d", "timeseries", "daily", time_col="ts", grain="day",
                      group="name", aggs="sum(age) AS age_sum, count(*) AS n"),
                _node("w", "window", "ranked", partition="name", order_by="ts",
                      exprs="row_number() AS rn\nsum(age_sum) AS running_age"),
                _node("q", "quality", "profile", cols="name, age_sum, running_age"),
                _node("s", "sample", "sampled", mode="rows", value=2),
                _node("o", "output", "out", order_by="column_name", limit=100)],
             "edges": [{"from": "a", "to": "t", "port": "in"},
                       {"from": "t", "to": "d", "port": "in"},
                       {"from": "d", "to": "w", "port": "in"},
                       {"from": "w", "to": "q", "port": "in"},
                       {"from": "w", "to": "s", "port": "in"},
                       {"from": "q", "to": "o", "port": "in"}]}
        service.workflow_save("adv", "ws_adv", "", CALLER, graph=g)
        out = service.workflow_run("adv", CALLER)
        assert out["ok"] is True, out["steps"]
        assert all(s["ok"] for s in out["steps"]), out["steps"]
        for view, expect_rows in [("daily", 3), ("ranked", 3), ("profile", 3), ("sampled", 2)]:
            res = service.analysis_sql("ws_adv", f'SELECT count(*) FROM "{view}"', CALLER)
            assert res["rows"][0][0] == expect_rows, view
        # 输出是质量画像的每列一行，按列名排序
        assert [r[0] for r in out["output"]["rows"]] == ["age_sum", "name", "running_age"]

    def test_preview_file_node_skips_downstream(self, service, tmp_path):
        """预览「文件」节点只重建它自己。

        下游可能引用刚被替换掉的数据里的列；若把下游一起重建，预览会连带失败，
        用户换个文件就再看不到自己的列。
        """
        from dbmcp.workflows import WorkflowStore

        csv = tmp_path / "d.csv"
        csv.write_text("uid,step\n1,visit\n", encoding="utf-8")
        service.workflows = WorkflowStore(tmp_path / "wf_prev.sqlite3")
        g = {"nodes": [
                _node("f", "file", "raw", path=str(csv)),
                _node("x", "filter", "filt", where="channel = 'x'"),   # 该列不存在
                _node("o", "output", "out", order_by="uid", limit=10)],
             "edges": [{"from": "f", "to": "x", "port": "in"},
                       {"from": "x", "to": "o", "port": "in"}]}
        res = service.workflow_preview_columns("ws_prev", g, "f", CALLER, refresh=True)
        assert not res.get("error"), res
        assert [c["name"] for c in res["columns"]] == ["uid", "step"]

    def test_file_node_directory_end_to_end(self, service, tmp_path):
        """画布的「文件」节点接受目录/通配：多文件落成跟着分片走的视图。

        按天导出的分片目录追加文件后，重跑流程即可看到新数据，不必重新导入。
        """
        import duckdb
        from dbmcp.workflows import WorkflowStore

        parts = tmp_path / "parts"
        parts.mkdir()

        def write_part(i):
            con = duckdb.connect()
            target = (parts / f"p{i}.parquet").as_posix()
            con.execute(f"COPY (SELECT {i} AS id, 'n{i}' AS name) TO '{target}' (FORMAT PARQUET)")
            con.close()

        write_part(0)
        write_part(1)
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [
                _node("f", "file", "raw", path=str(parts)),
                _node("o", "output", "out", order_by="id", limit=100)],
             "edges": [{"from": "f", "to": "o", "port": "in"}]}
        service.workflow_save("files", "ws_files", "", CALLER, graph=g)
        out = service.workflow_run("files", CALLER)
        assert out["ok"] is True, out["steps"]
        assert [r[0] for r in out["output"]["rows"]] == [0, 1]

        write_part(2)
        out2 = service.workflow_run("files", CALLER)
        assert [r[0] for r in out2["output"]["rows"]] == [0, 1, 2]

    def test_run_traced_records_graph_snapshot_and_step_status(self, service, tmp_path):
        """agent / 后台手工触发的运行也要进运行历史，并存下这次跑的图 + 节点状态。

        以前只有定时触发落 workflow_run，agent 跑完在界面上没有痕迹。
        """
        from dbmcp.workflows import WorkflowRunStore, WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        service.runs = WorkflowRunStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [
                _node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("o", "output", "out")],
             "edges": [{"from": "a", "to": "o", "port": "in"}]}
        service.workflow_save("traced", "ws_t", "", CALLER, graph=g)

        out = service.workflow_run_traced("traced", CALLER, triggered_by="agent")
        assert out["ok"] is True

        runs = service.workflow_runs_list("traced", 10)
        assert len(runs) == 1
        run = service.workflow_run_get(runs[0]["id"])
        assert run["status"] == "ok"
        assert run["triggered_by"] == "agent"
        # 图快照：节点与连线都在，跑完还能原样画出 DAG
        assert [n["id"] for n in run["graph_snap"]["nodes"]] == ["a", "o"]
        assert run["graph_snap"]["edges"][0]["from"] == "a"
        # 节点状态来自 steps
        nodes = {s.get("node") for s in run["steps"]}
        assert nodes == {"a", "o"}
        assert all(s["ok"] for s in run["steps"])

    def test_run_traced_marks_failure(self, service, tmp_path):
        """跑失败也要留痕（error 落在运行记录上，图快照照存）。"""
        from dbmcp.workflows import WorkflowRunStore, WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        service.runs = WorkflowRunStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [_node("a", "source", "bad", conn="demo/main", sql="SELECT * FROM nope")],
             "edges": []}
        service.workflow_save("broken", "ws_b", "", CALLER, graph=g)

        out = service.workflow_run_traced("broken", CALLER, triggered_by="manual")
        assert out["ok"] is False
        runs = service.workflow_runs_list("broken", 10)
        run = service.workflow_run_get(runs[0]["id"])
        assert run["status"] == "failed"
        assert run["error"]
        assert run["graph_snap"]["nodes"][0]["id"] == "a"

    def test_run_traced_is_single_flight_per_workflow(self, service, tmp_path):
        """同一流程同时只跑一份——手工与 agent 两个入口都在 workflow_run_traced。

        两边都会操作同一个 DuckDB 工作区（同名数据集会互相覆盖），
        调度侧的判断管不到这两个入口。
        """
        from dbmcp.service import QueryRejected
        from dbmcp.workflows import WorkflowRunStore, WorkflowStore

        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        service.workflows.save("busy", "ws_sf", "SELECT 1", [])
        service.runs = WorkflowRunStore(tmp_path / "wf.sqlite3")
        service.runs.start("busy", triggered_by="manual")   # 模拟另一个入口正在跑
        with pytest.raises(QueryRejected, match="正在运行"):
            service.workflow_run_traced("busy", CALLER)
        # 被挡下的这次不该留下第二条记录
        assert len(service.workflow_runs_list("busy", 10)) == 1

    def test_run_traced_does_not_leave_ghost_record_for_unknown_name(self, service, tmp_path):
        """流程名拼错时不该先插一条 running 再失败：那会留下「运行失败」的幽灵记录。"""
        from dbmcp.workflows import WorkflowError, WorkflowRunStore, WorkflowStore

        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        service.runs = WorkflowRunStore(tmp_path / "wf.sqlite3")
        with pytest.raises(WorkflowError):
            service.workflow_run_traced("no-such-workflow", CALLER)
        assert service.workflow_runs_list("no-such-workflow", 10) == []

    def test_graph_multi_output_end_to_end(self, service, tmp_path):
        """两个 output 节点：都能物化为视图并独立预览；outputs 列表包含两条结果。"""
        from dbmcp.workflows import WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [
                _node("s", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("o1", "output", "top", order_by="age DESC", limit=1),
                _node("o2", "output", "bottom", order_by="age ASC", limit=1)],
             "edges": [{"from": "s", "to": "o1", "port": "in"},
                       {"from": "s", "to": "o2", "port": "in"}]}
        service.workflow_save("multi_out", "ws_mo", "", CALLER, graph=g)
        out = service.workflow_run("multi_out", CALLER)
        assert out["ok"] is True
        # outputs 数组：两个 output 各自的结果
        outputs = out.get("outputs", [])
        by_name = {o["name"]: o for o in outputs}
        assert "top" in by_name and "bottom" in by_name
        # top 拿最大年龄（carol=41）；bottom 拿最小（bob=25）
        top_row = by_name["top"]["rows"][0]
        bot_row = by_name["bottom"]["rows"][0]
        age_idx = by_name["top"]["columns"].index("age")
        assert top_row[age_idx] == 41
        assert bot_row[age_idx] == 25

    def test_preview_columns_lazy_and_refresh(self, service, tmp_path):
        """preview_columns：懒建模式复用已存 view；refresh=True 强制重建。"""
        g = {"nodes": [
                _node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("b", "filter", "adults", where="age >= 30"),
                _node("c", "aggregate", "stats", group="", aggs="count(*) AS n")],
             "edges": [{"from": "a", "to": "b", "port": "in"},
                       {"from": "b", "to": "c", "port": "in"}]}
        # 首次预览 b：懒建应从空工作区物化 source a + step b
        out = service.workflow_preview_columns("ws1", g, "b", CALLER)
        assert out["columns"] and {c["name"] for c in out["columns"]} == {"id", "name", "age"}
        assert "error" not in out
        # 第二次同节点：懒模式命中已建 view，直接 DESCRIBE
        out2 = service.workflow_preview_columns("ws1", g, "b", CALLER)
        assert out2 == out
        # 预览 c：会追加建 c，b 已存不再重跑
        outc = service.workflow_preview_columns("ws1", g, "c", CALLER)
        assert {c["name"] for c in outc["columns"]} == {"n"}
        # refresh=True 强制重建
        out_r = service.workflow_preview_columns("ws1", g, "b", CALLER, refresh=True)
        assert out_r == out

    def test_preview_columns_missing_node(self, service):
        g = {"nodes": [_node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users")],
             "edges": []}
        out = service.workflow_preview_columns("ws1", g, "not-exist", CALLER)
        assert out["columns"] == [] and "不在流程中" in out["error"]

    def test_preview_output_node_returns_upstream_columns(self, service):
        """output 节点不物化 view（SQL 只是 SELECT ..），预览它=预览它的上游。"""
        g = {"nodes": [
                _node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("b", "filter", "adults", where="age >= 30"),
                _node("o", "output", "report", order_by="age DESC", limit=10)],
             "edges": [{"from": "a", "to": "b", "port": "in"},
                       {"from": "b", "to": "o", "port": "in"}]}
        # 直接预览 output 节点 —— 老版本会 DESCRIBE "report" 报表不存在
        out = service.workflow_preview_columns("ws1", g, "o", CALLER)
        assert "error" not in out or not out["error"]
        # 拿到的是上游 filter 「adults」的列（=users 的所有列）
        names = {c["name"] for c in out["columns"]}
        assert names == {"id", "name", "age"}

    def test_preview_node_output_returns_upstream_rows(self, service):
        """output 节点的预览行 = 上游 filter 后的行数。"""
        g = {"nodes": [
                _node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("b", "filter", "adults", where="age >= 30"),
                _node("o", "output", "report", limit=10)],
             "edges": [{"from": "a", "to": "b", "port": "in"},
                       {"from": "b", "to": "o", "port": "in"}]}
        out = service.workflow_preview_node("ws1", g, "o", CALLER, limit=10)
        assert "error" not in out or not out["error"]
        # alice(30) + carol(41) 两行 ≥ 30
        assert out["row_count"] == 2

    def test_preview_output_node_without_upstream_returns_error(self, service):
        """output 悬空 → compile_graph 先报缺输入连线，返回友好错误不 500。"""
        g = {"nodes": [_node("o", "output", "report", limit=10)], "edges": []}
        out = service.workflow_preview_columns("ws1", g, "o", CALLER)
        assert out["columns"] == []
        assert "缺少输入连线" in (out.get("error") or "") or "未连接上游" in (out.get("error") or "")

    def test_preview_columns_compile_error(self, service):
        """编译失败 → 返回 {columns:[], error}，不抛异常。"""
        g = {"nodes": [_node("a", "filter", "f", where="x")], "edges": []}
        out = service.workflow_preview_columns("ws1", g, "a", CALLER)
        assert out["columns"] == [] and "编译流程失败" in out["error"]

    def test_preview_columns_upstream_error(self, service):
        """上游连接不存在 → error 携带节点名，不抛。"""
        g = {"nodes": [
                _node("a", "source", "bad_src", conn="nope/nope", sql="SELECT 1"),
                _node("b", "filter", "flt", where="1=1")],
             "edges": [{"from": "a", "to": "b", "port": "in"}]}
        out = service.workflow_preview_columns("ws1", g, "b", CALLER)
        assert out["columns"] == [] and "bad_src" in out["error"]

    def test_three_way_join_actually_runs_in_duckdb(self, service, tmp_path):
        """回归：3 路 JOIN 生成的 SQL 必须能在 DuckDB 里真跑通（不是只 parse 通过）。
        之前一版把 A JOIN B JOIN C ON <整段> 写成没有中间 ON，DuckDB 直接语法错。"""
        import sqlite3

        from dbmcp.workflows import WorkflowStore

        # 建三张表放到 sqlite（demo/main）里
        with sqlite3.connect(service.config.get_connection("demo", "main").database) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS t3o(id INTEGER, uid INTEGER);
                DELETE FROM t3o; INSERT INTO t3o VALUES (1,1),(2,2),(3,3);
                CREATE TABLE IF NOT EXISTS t3u(id INTEGER, city TEXT);
                DELETE FROM t3u; INSERT INTO t3u VALUES (1,'SH'),(2,'BJ'),(3,'SZ');
                CREATE TABLE IF NOT EXISTS t3g(id INTEGER, oid INTEGER, gname TEXT);
                DELETE FROM t3g; INSERT INTO t3g VALUES (1,1,'x'),(2,2,'y'),(3,3,'z');
            """)
            c.commit()
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [
            _node("s1", "source", "j_orders", conn="demo/main", sql="SELECT * FROM t3o"),
            _node("s2", "source", "j_users", conn="demo/main", sql="SELECT * FROM t3u"),
            _node("s3", "source", "j_goods", conn="demo/main", sql="SELECT * FROM t3g"),
            _node("j", "join", "j_all", kind="INNER",
                  on="a.uid=b.id AND a.id=c.oid", ports_n=3,
                  select="a.id AS oid, b.city, c.gname"),
            _node("o", "output", "j_out", order_by="oid", limit=10)],
            "edges": [{"from": "s1", "to": "j", "port": "in_1"},
                      {"from": "s2", "to": "j", "port": "in_2"},
                      {"from": "s3", "to": "j", "port": "in_3"},
                      {"from": "j", "to": "o", "port": "in"}]}
        service.workflow_save("j3wf", "ws_j3", "", CALLER, graph=g)
        out = service.workflow_run("j3wf", CALLER)
        assert out["ok"] is True, out
        assert out["output"]["row_count"] == 3
        # 结果集含三列且行匹配
        assert set(out["output"]["columns"]) == {"oid", "city", "gname"}

    def test_preview_node_returns_rows(self, service):
        g = {"nodes": [
                _node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users"),
                _node("b", "filter", "adults", where="age >= 30")],
             "edges": [{"from": "a", "to": "b", "port": "in"}]}
        out = service.workflow_preview_node("ws1", g, "b", CALLER, limit=10)
        assert set(out["columns"]) == {"id", "name", "age"}
        # alice(30) + carol(41) 两行
        assert out["row_count"] == 2

    def test_preview_node_limit_clamped(self, service):
        g = {"nodes": [_node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users")],
             "edges": []}
        out = service.workflow_preview_node("ws1", g, "a", CALLER, limit=10000)
        # 上限 1000，clamp 不抛
        assert out["row_count"] <= 1000

    def test_agent_save_workflow_guard(self, service, tmp_path):
        """agent 侧保存（allow_replace_graph=False）：可建/覆盖脚本式，不可覆盖人画的 DAG。"""
        from dbmcp.workflows import WorkflowStore
        svc = service
        svc.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        svc.analysis_import("ws1", "u", "demo", "main", "SELECT * FROM users", CALLER)
        # agent 创建 + 迭代覆盖自己的脚本式 workflow
        svc.workflow_save("agent-wf", "ws1", "SELECT 1", CALLER, allow_replace_graph=False)
        wf = svc.workflow_save("agent-wf", "ws1", "SELECT 2", CALLER, allow_replace_graph=False)
        assert wf["script"] == "SELECT 2"
        # 人画的 DAG：agent 同名保存被拒
        g = {"nodes": [_node("a", "source", "u", conn="demo/main", sql="SELECT 1")], "edges": []}
        svc.workflow_save("human-dag", "ws1", "", CALLER, graph=g)
        with pytest.raises(ValueError, match="cannot be overwritten"):
            svc.workflow_save("human-dag", "ws1", "SELECT 1", CALLER, allow_replace_graph=False)
        # 后台侧（默认 allow_replace_graph=True）不受限
        svc.workflow_save("human-dag", "ws1", "", CALLER, graph=g)

    def test_seeded_example_runs_on_fresh_install(self, tmp_path):
        """示例流程必须在全新安装上就能跑通：它引用的 demo/shop 连接与示例库一起播种，
        以前引用的是本机 e2e 才有的 MySQL 库，新用户点 ▶ 必然报连接不存在。"""
        from dbmcp.approvals import ApprovalStore
        from dbmcp.examples import EXAMPLE_NAME, seed_demo_db, seed_examples
        from dbmcp.workflows import WorkflowStore
        db = seed_demo_db(tmp_path)
        cfg = AppConfig.model_validate({"projects": {"demo": {"connections": {"shop": {
            "engine": "sqlite", "database": str(db), "environment": "local"}}}}})
        svc = DbmService(cfg, AuditStore(tmp_path / "a.sqlite3"),
                         ApprovalStore(tmp_path / "a.sqlite3"))
        svc.analysis = AnalysisStore(tmp_path / "analysis")
        svc.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        try:
            assert seed_examples(svc.workflows, tmp_path) is True
            out = svc.workflow_run(EXAMPLE_NAME, CALLER)
            assert out["ok"] is True, out["steps"]
            cols = out["output"]["columns"]
            rows = out["output"]["rows"]
            assert "roi" in cols and len(rows) == 5          # 五个渠道各一行
            roi = [r[cols.index("roi")] for r in rows]
            assert roi == sorted(roi, reverse=True) and all(v > 0 for v in roi)
        finally:
            svc.close()

    def test_seeded_advanced_examples_run(self, tmp_path):
        """新加三条示例必须开箱能跑：分别演示时序/窗口、ASOF 时点关联、质量/逆透视/抽样。"""
        from dbmcp.approvals import ApprovalStore
        from dbmcp.examples import (ASOF_EXAMPLE_NAME, PROFILE_EXAMPLE_NAME, TS_EXAMPLE_NAME,
                                    seed_examples)
        from dbmcp.workflows import WorkflowStore
        # 不配任何项目/连接：示例流程读预装的 CSV/Parquet，必须零配置就能跑
        cfg = AppConfig.model_validate({"projects": {}})
        svc = DbmService(cfg, AuditStore(tmp_path / "a.sqlite3"),
                         ApprovalStore(tmp_path / "a.sqlite3"))
        svc.analysis = AnalysisStore(tmp_path / "analysis")
        svc.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        try:
            assert seed_examples(svc.workflows, tmp_path, svc.analysis) is True
            names = {w.name for w in svc.workflows.list()}
            assert {TS_EXAMPLE_NAME, ASOF_EXAMPLE_NAME, PROFILE_EXAMPLE_NAME} <= names
            assert (tmp_path / "demo" / "parts" / "part-01.parquet").exists()
            assert (tmp_path / "analysis" / "demo.duckdb").exists()

            ts = svc.workflow_run(TS_EXAMPLE_NAME, CALLER)
            assert ts["ok"] is True, ts["steps"]
            cols = ts["output"]["columns"]
            assert {"ts", "channel", "cum_revenue"} <= set(cols)
            ch_i, cum_i = cols.index("channel"), cols.index("cum_revenue")
            last: dict[str, float] = {}
            for r in ts["output"]["rows"]:  # 每个渠道的累计收入单调不减
                assert r[cum_i] >= last.get(r[ch_i], float("-inf"))
                last[r[ch_i]] = r[cum_i]

            asof = svc.workflow_run(ASOF_EXAMPLE_NAME, CALLER)
            assert asof["ok"] is True, asof["steps"]
            a_cols = asof["output"]["columns"]
            assert "quote_px" in a_cols and asof["output"]["row_count"] == 60
            t_i, q_i = a_cols.index("trade_ts"), a_cols.index("quote_ts")
            assert all(r[q_i] <= r[t_i] for r in asof["output"]["rows"])  # 匹配的是「之前」的报价

            prof = svc.workflow_run(PROFILE_EXAMPLE_NAME, CALLER)
            assert prof["ok"] is True, prof["steps"]
            outs = {o["name"]: o for o in prof["outputs"]}
            assert outs["quality_report"]["row_count"] == 6       # 六列各一行
            assert outs["sample_report"]["row_count"] > 0         # 20% 抽样不空
            assert outs["metrics_report"]["row_count"] == 5 * 3   # 五渠道 × 三指标
        finally:
            svc.close()

    def test_seeded_business_examples_run(self, tmp_path):
        """后加的三条业务示例必须开箱能跑：漏斗 / RFM 分层 / 日波动预警。"""
        from dbmcp.approvals import ApprovalStore
        from dbmcp.examples import (DOD_EXAMPLE_NAME, FUNNEL_EXAMPLE_NAME, RFM_EXAMPLE_NAME,
                                    seed_examples)
        from dbmcp.workflows import WorkflowStore
        cfg = AppConfig.model_validate({"projects": {}})
        svc = DbmService(cfg, AuditStore(tmp_path / "a.sqlite3"),
                         ApprovalStore(tmp_path / "a.sqlite3"))
        svc.analysis = AnalysisStore(tmp_path / "analysis")
        svc.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        try:
            assert seed_examples(svc.workflows, tmp_path, svc.analysis) is True
            names = {w.name for w in svc.workflows.list()}
            assert {FUNNEL_EXAMPLE_NAME, RFM_EXAMPLE_NAME, DOD_EXAMPLE_NAME} <= names

            fn = svc.workflow_run(FUNNEL_EXAMPLE_NAME, CALLER)
            assert fn["ok"] is True, fn["steps"]
            f_cols = fn["output"]["columns"]
            steps = [r[f_cols.index("step")] for r in fn["output"]["rows"]]
            assert steps == ["visit", "add_cart", "order", "pay"]     # 漏斗顺序固定
            users = [r[f_cols.index("users")] for r in fn["output"]["rows"]]
            assert users == sorted(users, reverse=True)               # 每层人数单调递减
            assert fn["output"]["rows"][0][f_cols.index("pct_of_visit")] == 100.0

            rfm = svc.workflow_run(RFM_EXAMPLE_NAME, CALLER)
            assert rfm["ok"] is True, rfm["steps"]
            r_cols = rfm["output"]["columns"]
            segs = {r[r_cols.index("segment")] for r in rfm["output"]["rows"]}
            assert segs == {"高价值", "成长", "一般", "流失风险"}
            pct = sum(r[r_cols.index("user_pct")] for r in rfm["output"]["rows"])
            assert 99.0 <= pct <= 101.0                               # 占比四舍五入后约等于 100

            dod = svc.workflow_run(DOD_EXAMPLE_NAME, CALLER)
            assert dod["ok"] is True, dod["steps"]
            d_cols = dod["output"]["columns"]
            assert dod["output"]["row_count"] > 0
            assert all(abs(r[d_cols.index("dod_pct")]) >= 100 for r in dod["output"]["rows"])
            outs = {o["name"]: o for o in dod["outputs"]}
            assert outs["daily_trend"]["row_count"] > outs["alerts"]["row_count"]
        finally:
            svc.close()

    def test_seed_examples_upgrades_old_templates(self, tmp_path):
        """旧版示例（含取数节点、依赖连接）应被新模板覆盖，缺的示例补齐。"""
        from dbmcp.examples import EXAMPLE_NAMES, EXAMPLE_NAME, seed_examples
        from dbmcp.workflows import WorkflowStore
        store = WorkflowStore(tmp_path / "wf.sqlite3")
        old = {"nodes": [{"id": "n1", "type": "source", "name": "orders",
                          "cfg": {"conn": "demo/shop", "sql": "SELECT * FROM orders"}}],
               "edges": []}
        store.save(EXAMPLE_NAME, "ws1", "", [], graph=old)
        assert seed_examples(store, tmp_path) is True
        graph = store.get(EXAMPLE_NAME).graph
        types = {n["type"] for n in graph["nodes"]}
        assert "source" not in types and "file" in types  # 已换成文件节点
        assert set(EXAMPLE_NAMES) <= {w.name for w in store.list()}
        store.close()

    def test_seed_examples_fills_in_for_existing_install(self, tmp_path):
        """升级场景：库里已有用户流程但一条示例都没有，重启时应补装示例。"""
        from dbmcp.examples import EXAMPLE_NAMES, seed_examples
        from dbmcp.workflows import WorkflowStore
        store = WorkflowStore(tmp_path / "wf.sqlite3")
        store.save("我自己的流程", "ws1", "", [], graph={"nodes": [], "edges": []})
        assert seed_examples(store, tmp_path) is True
        names = {w.name for w in store.list()}
        assert set(EXAMPLE_NAMES) <= names and "我自己的流程" in names
        # 已经有示例时不再重复安装
        assert seed_examples(store, tmp_path) is False
        store.close()

    def test_seed_examples(self, tmp_path):
        """首次启动播种内置示例；已有 workflow 或已播种过则不动。"""
        from dbmcp.examples import EXAMPLE_NAME, seed_examples
        from dbmcp.workflows import WorkflowStore
        store = WorkflowStore(tmp_path / "wf.sqlite3")
        assert seed_examples(store, tmp_path) is True
        wf = store.get(EXAMPLE_NAME)
        assert wf.graph and len(wf.graph["nodes"]) == 8 and wf.chart["type"] == "bar"
        assert (tmp_path / "demo" / "channel_cost.csv").exists()
        assert (tmp_path / "demo" / "shop.sqlite3").exists()   # 示例库随流程一起播种
        assert seed_examples(store, tmp_path) is False  # 幂等
        store.delete(EXAMPLE_NAME)
        store.save("mine", "ws", "SELECT 1", [])
        assert seed_examples(store, tmp_path) is False  # 删了示例但有别的 → 不复活

    def test_run_graph_unsaved_and_compile_error(self, service, tmp_path):
        from dbmcp.workflows import WorkflowStore
        service.workflows = WorkflowStore(tmp_path / "wf.sqlite3")
        g = {"nodes": [_node("a", "source", "u", conn="demo/main", sql="SELECT * FROM users")],
             "edges": []}
        out = service.workflow_run_graph("ws1", g, CALLER)
        assert out["ok"] is True and out["output"]["row_count"] == 3
        bad = service.workflow_run_graph("ws1", {"nodes": [], "edges": []}, CALLER)
        assert bad["ok"] is False and "为空" in bad["steps"][0]["error"]

