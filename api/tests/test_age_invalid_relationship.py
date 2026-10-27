"""A malformed annotation must not discard the whole optional AGE projection."""
from unittest.mock import MagicMock

from app.modules.nl_query import schema_graph as graph


def test_invalid_identifier_is_never_executed_but_valid_relationships_commit(monkeypatch):
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    monkeypatch.setattr(graph, "_make_age_conn", lambda _: conn)
    valid = {"schema_name": "ORBHRM", "from_table": "PYEMPIMG", "to_table": "PYEMPMAS",
             "from_column": "PYEMPCDE", "to_column": "PYEMPCDE"}
    invalid = {**valid, "from_table": "PYSUMATN_LOG\tPYEMPCDE"}
    out = graph.build_schema_graph_sync("unused", [invalid, valid], "d", "t")
    assert out == {"nodes": 2, "edges": 1, "skipped_relationships": 1}
    assert cursor.execute.call_count == 3
    assert all("PYSUMATN_LOG" not in call.args[0] for call in cursor.execute.call_args_list)
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
    conn.close.assert_called_once()
