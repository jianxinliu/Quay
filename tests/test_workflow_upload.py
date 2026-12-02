"""画布「文件」节点的本地上传：service 落盘/复用 + 后台 HTTP 路由。"""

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
from dbmcp.service import CallerInfo, DbmService
from dbmcp.workflows import WorkflowError

TOKEN = "test-admin-token"
CALLER = CallerInfo(agent="pytest/1.0", session_id="s1")


@pytest.fixture
def client(tmp_path):
    db_file = tmp_path / "biz.sqlite3"
    conn = sqlite3.connect(db_file)
    conn.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);")
    conn.commit()
    conn.close()
    cfg = AppConfig.model_validate({"projects": {"demo": {"connections": {"main": {
        "engine": "sqlite", "database": str(db_file), "environment": "dev",
    }}}}})
    svc = DbmService(cfg, AuditStore(tmp_path / "a.sqlite3"), ApprovalStore(tmp_path / "a.sqlite3"))
    svc.data_dir = str(tmp_path / "data")
    mcp = build_mcp(svc)
    mount_admin(mcp, svc, admin_token=TOKEN)
    with TestClient(mcp.http_app()) as tc:
        tc.post("/admin/login", data={"token": TOKEN})
        yield tc, svc


def _csv(rows: str = "id,name\n1,alice\n2,bob\n") -> bytes:
    return rows.encode()


class TestUploadSource:
    def test_saves_under_data_uploads(self, client):
        _tc, svc = client
        info = svc.workflow_upload_source("sales.csv", _csv())
        assert info["reused"] is False
        assert info["name"] == "sales.csv"
        assert info["path"].endswith("/uploads/sales.csv")
        assert open(info["path"], "rb").read() == _csv()
        assert svc.workflow_list_sources()[0]["path"] == info["path"]

    def test_same_content_is_reused(self, client):
        _tc, svc = client
        first = svc.workflow_upload_source("sales.csv", _csv())
        second = svc.workflow_upload_source("sales.csv", _csv())
        assert second["reused"] is True
        assert second["path"] == first["path"]

    def test_same_name_different_content_keeps_both(self, client):
        _tc, svc = client
        first = svc.workflow_upload_source("sales.csv", _csv())
        second = svc.workflow_upload_source("sales.csv", _csv("id,name\n9,zed\n"))
        assert second["reused"] is False
        assert second["path"] != first["path"]
        # 名字带内容指纹，两份都能在清单里
        names = {u["name"] for u in svc.workflow_list_sources()}
        assert first["name"] in names and second["name"] in names
        assert len(names) == 2

    def test_rejects_unknown_extension_and_empty(self, client):
        _tc, svc = client
        with pytest.raises(WorkflowError, match="只接受"):
            svc.workflow_upload_source("passwd", b"root:x:0:0")
        with pytest.raises(WorkflowError, match="只接受"):
            svc.workflow_upload_source("id_rsa.csv.exe", b"MZ")
        with pytest.raises(WorkflowError, match="内容为空"):
            svc.workflow_upload_source("empty.csv", b"")

    def test_accepts_xlsx_and_imports_it(self, client):
        """上传 Excel 后可原样交给分析工作区导入（首 sheet 物化成表）。"""
        import io

        from openpyxl import Workbook

        _tc, svc = client
        svc.analysis = AnalysisStore(Path(svc.data_dir) / "analysis")
        book = Workbook()
        book.active.append(["id", "name"])
        book.active.append([1, "alice"])
        buf = io.BytesIO()
        book.save(buf)
        info = svc.workflow_upload_source("book.xlsx", buf.getvalue())
        assert info["name"] == "book.xlsx" and info["path"].endswith(".xlsx")
        out = svc.analysis_import_file("ws_up", "book", info["path"], CALLER)
        assert out["rows"] == 1

    def test_rejects_oversize(self, client):
        _tc, svc = client
        svc._MAX_UPLOAD_BYTES = 4
        with pytest.raises(WorkflowError, match="上限"):
            svc.workflow_upload_source("big.csv", b"12345")

    def test_requires_data_dir(self, client):
        _tc, svc = client
        svc.data_dir = None
        with pytest.raises(WorkflowError, match="data_dir"):
            svc.workflow_upload_source("sales.csv", _csv())


class TestUploadRoutes:
    def test_upload_then_list(self, client):
        tc, _svc = client
        r = tc.post("/admin/workflows/upload", content=_csv(),
                    headers={"X-Filename": "channel%20cost.csv"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["name"] == "channel cost.csv"      # 头里是 URL 编码，要解码
        assert body["size"] == len(_csv())

        files = tc.get("/admin/workflows/uploads").json()["files"]
        assert [f["name"] for f in files] == ["channel cost.csv"]

    def test_upload_rejects_bad_extension(self, client):
        tc, _svc = client
        r = tc.post("/admin/workflows/upload", content=b"MZ",
                    headers={"X-Filename": "evil.exe"})
        assert r.status_code == 400
        assert "只接受" in r.json()["error"]
