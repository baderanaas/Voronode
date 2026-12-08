"""Logs are JSON unless the environment is explicitly a development one."""

import pytest

from voronode_logging.logger import StructuredFormatter


def test_unset_env_means_production_json(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)

    assert StructuredFormatter("svc")._is_dev is False


@pytest.mark.parametrize("env", ["development", "DEV", "local"])
def test_development_env_gets_readable_logs(monkeypatch, env):
    monkeypatch.delenv("ENV", raising=False)

    assert StructuredFormatter("svc", env)._is_dev is True


def test_explicit_env_wins_over_the_variable(monkeypatch):
    monkeypatch.setenv("ENV", "development")

    assert StructuredFormatter("svc", "production")._is_dev is False
