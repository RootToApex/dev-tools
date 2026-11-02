"""모델 호출 부수 장부. 프롬프트·응답은 보관하지 않는다."""
import time
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

from .util import read_json, write_json

_rows = []
_lock = Lock()
_current = ContextVar("model_call", default=None)


def checkpoint():
    with _lock:
        return len(_rows)


def since(start):
    with _lock:
        return [dict(r) for r in _rows[start:]]


@contextmanager
def track(stage, attempt=1):
    row = {"stage": stage, "attempt": attempt, "elapsed_seconds": 0.0,
           "success": True, "estimated_usd": None}
    token = _current.set(row)
    started = time.monotonic()
    try:
        yield row
    except BaseException:
        row["success"] = False
        raise
    finally:
        row["elapsed_seconds"] = time.monotonic() - started
        _current.reset(token)
        with _lock:
            _rows.append(row)


def active():
    return _current.get() is not None


def set_cost(value):
    row = _current.get()
    if row is not None and isinstance(value, (int, float)):
        row["estimated_usd"] = value


def invoke(stage, attempt, fn, *args, **kwargs):
    with track(stage, attempt):
        return fn(*args, **kwargs)


def summarize(rows):
    out = {}
    for r in rows:
        s = out.setdefault(r["stage"], {"calls": 0, "estimated_usd": 0.0, "unknown_cost_calls": 0})
        s["calls"] += 1
        if r["estimated_usd"] is None:
            s["unknown_cost_calls"] += 1
        else:
            s["estimated_usd"] += r["estimated_usd"]
    return out


def save(sd, start):
    """gen/gen-tasks 의 장부도 다음 improve 에 전달한다."""
    h = read_json(sd / "history.json", {})
    h.setdefault("call_ledger", []).extend(since(start))
    h["call_summary"] = summarize(h["call_ledger"])
    write_json(sd / "history.json", h)
