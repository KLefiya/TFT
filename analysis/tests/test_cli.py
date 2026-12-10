"""命令行冒烟测试：build-knowledge 要真的把知识库写到磁盘。"""

from synthetic import make_warehouse
from typer.testing import CliRunner

from tft_analysis.cli import app
from tft_analysis.storage.db import Warehouse


def test_build_knowledge_writes_files(tmp_path, monkeypatch):
    db = tmp_path / "t.duckdb"
    make_warehouse(60, wh=Warehouse(db)).con.close()
    monkeypatch.setenv("TFT_DB_PATH", str(db))
    monkeypatch.setenv("TFT_KNOWLEDGE_DIR", str(tmp_path / "k"))
    result = CliRunner().invoke(app, ["build-knowledge", "--lam", "-1", "--eval-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "k" / "comps.json").exists()
    assert not (tmp_path / "k" / "model_meta.json").exists()  # --lam -1：不训练学习型排序
