"""分析工作台的后台接口：SUMMARIZE 画像与 Parquet/CSV 导出（真实 HTTP 路由）。"""

import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from dbmcp.admin import mount_admin
from dbmcp.analysis import AnalysisStore
from dbmcp.approvals import ApprovalStore
from dbmcp.audit.log import AuditStore
from dbmcp.config import AppConfig
from dbmcp.server import build_mcp
from dbmcp.service import DbmService

TOKEN = "test-admin-token"


@pytest.fixture
def client(tmp_path):
    db_file = tmp_path / "biz.sqlite3"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, age INTEGER);"
        "INSERT INTO users (name, age) VALUES ('alice', 30), ('bob', 25), ('carol', 41);"
    )
    conn.commit()
    conn.close()
    cfg = AppConfig.model_validate({"projects": {"demo": {"connections": {"main": {
        "engine": "sqlite", "database": str(db_file), "environment": "dev",
    }}}}})
    svc = DbmService(cfg, AuditStore(tmp_path / "a.sqlite3"), ApprovalStore(tmp_path / "a.sqlite3"))
    svc.data_dir = str(tmp_path / "data")
    svc.analysis = AnalysisStore(tmp_path / "analysis")
    mcp = build_mcp(svc)
    mount_admin(mcp, svc, admin_token=TOKEN)
    with TestClient(mcp.http_app()) as tc:
        tc.post("/admin/login", data={"token": TOKEN})
        yield tc, svc
    svc.close()


def _import_users(tc) -> None:
    r = tc.post("/admin/analysis/import", data={
        "workspace": "ws", "dataset": "u", "conn": "demo/main", "sql": "SELECT * FROM users"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_summarize_route(client):
    tc, _ = client
    _import_users(tc)
    r = tc.post("/admin/analysis/summarize", data={"conn": "analysis/ws", "target": "u"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert [row[0] for row in body["rows"]] == ["id", "name", "age"]


def test_export_parquet_route(client):
    tc, _ = client
    _import_users(tc)
    r = tc.post("/admin/analysis/export",
                data={"conn": "analysis/ws", "target": "u", "format": "parquet"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert "attachment" in r.headers["content-disposition"]
    assert ".parquet" in r.headers["content-disposition"]
    assert len(r.content) > 0
    # 写回临时文件用 DuckDB 读一遍，确认是真 Parquet
    import duckdb
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as f:
        f.write(r.content)
        path = f.name
    try:
        con = duckdb.connect()
        assert con.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()[0] == 3
        con.close()
    finally:
        Path(path).unlink(missing_ok=True)


def test_export_csv_route_and_bad_format(client):
    tc, _ = client
    _import_users(tc)
    r = tc.post("/admin/analysis/export",
                data={"conn": "analysis/ws", "target": "SELECT name FROM u ORDER BY name",
                      "format": "csv"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0] == "name"
    bad = tc.post("/admin/analysis/export",
                  data={"conn": "analysis/ws", "target": "u", "format": "xlsx"})
    assert bad.status_code == 400
    assert "parquet/csv" in bad.json()["error"]
