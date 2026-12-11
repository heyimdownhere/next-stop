import json

from app.util import dumps


def test_dumps_is_compact_and_keeps_orjson_behaviour():
    out = dumps({"a": [1, 2.5, "é"], 3: None, "n": float("nan"), "x": [float("inf")]})
    assert b" " not in out
    assert json.loads(out) == {"a": [1, 2.5, "é"], "3": None, "n": None, "x": [None]}
