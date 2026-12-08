"""Postgres pools replace connections the server dropped (Neon idles them out)."""

from unittest.mock import patch

from psycopg_pool import ConnectionPool

from backend.core import db


def test_app_pool_checks_connections_and_retires_idle_ones():
    with patch.object(db, "ConnectionPool") as pool_cls, patch.object(db, "_pool", None):
        pool_cls.check_connection = ConnectionPool.check_connection
        db.open_pool()

    kwargs = pool_cls.call_args.kwargs
    assert kwargs["check"] is ConnectionPool.check_connection
    assert kwargs["max_idle"] < 300


def test_checkpoint_pool_uses_langgraph_settings_and_checks():
    with patch.object(db, "ConnectionPool") as pool_cls, patch.object(db, "_checkpoint_pool", None):
        pool_cls.check_connection = ConnectionPool.check_connection
        first = db.get_checkpoint_pool()
        second = db.get_checkpoint_pool()

    assert first is second
    kwargs = pool_cls.call_args.kwargs
    assert kwargs["check"] is ConnectionPool.check_connection
    assert kwargs["kwargs"]["autocommit"] is True
    assert kwargs["kwargs"]["prepare_threshold"] == 0
    assert kwargs["kwargs"]["row_factory"].__name__ == "dict_row"
    pool_cls.assert_called_once()


def test_concurrent_first_calls_open_one_checkpoint_pool():
    import time
    from concurrent.futures import ThreadPoolExecutor

    def slow_pool(*args, **kwargs):
        time.sleep(0.2)
        return object()

    with patch.object(db, "ConnectionPool", side_effect=slow_pool) as pool_cls,          patch.object(db, "_checkpoint_pool", None):
        with ThreadPoolExecutor(max_workers=4) as pool:
            pools = list(pool.map(lambda _: db.get_checkpoint_pool(), range(4)))

    assert pool_cls.call_count == 1
    assert all(p is pools[0] for p in pools)
