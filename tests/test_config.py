from pathlib import Path

from tw_stock_mcp import config


def test_installed_package_stores_data_in_home(monkeypatch):
    monkeypatch.delenv("TW_STOCK_MCP_DATA_DIR", raising=False)
    monkeypatch.setattr(config, "_project_root", lambda: None)
    assert config.default_data_dir() == Path.home() / ".tw-stock-mcp"


def test_data_dir_env_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("TW_STOCK_MCP_DATA_DIR", str(tmp_path))
    assert config.default_data_dir() == tmp_path
