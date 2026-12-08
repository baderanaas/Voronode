"""Unit tests for Neo4jClient.run_read_query read-only enforcement."""

from unittest.mock import MagicMock, patch

import pytest

from backend.graph import client as client_module


def _client_with(records, query_type):
    with patch.object(client_module.GraphDatabase, "driver"):
        c = client_module.Neo4jClient()

    result = MagicMock()
    result.__iter__.return_value = iter(records)
    result.consume.return_value.query_type = query_type

    tx = MagicMock()
    tx.run.return_value = result
    session = MagicMock()
    session.begin_transaction.return_value.__enter__.return_value = tx
    c.driver.session.return_value.__enter__.return_value = session
    return c, tx


def _record(data):
    rec = MagicMock()
    rec.keys.return_value = list(data)
    rec.__getitem__.side_effect = data.__getitem__
    return rec


def test_read_query_is_committed_and_returned():
    c, tx = _client_with([_record({"n": 1})], "r")

    assert c.run_read_query("MATCH (n) RETURN 1 AS n") == [{"n": 1}]
    tx.commit.assert_called_once()


@pytest.mark.parametrize("query_type", ["w", "rw", "s"])
def test_non_read_query_is_refused_and_not_committed(query_type):
    c, tx = _client_with([], query_type)

    with pytest.raises(PermissionError):
        c.run_read_query("MATCH (n) DETACH DELETE n")
    tx.commit.assert_not_called()
