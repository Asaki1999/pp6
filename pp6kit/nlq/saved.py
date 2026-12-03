"""收藏查询：用户显式存下的常用查询，与「最近查询」分开。

区别在于来源：
  - 最近查询（history.py）：系统自动记，30 条滚动，旧的自然被挤掉；
  - 收藏（这里）：用户点「存为常用」才进来的，不滚动、不掉，直到手动删除。

顾问的日常里有一批固定查询（项目清单、按状态统计、本月工时……），
每个客户库都要跑一遍——这是收藏的价值，历史做不到（会被新查询挤掉）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

MAX_ITEMS = 50
MAX_SQL_CHARS = 4000
MAX_Q_CHARS = 300


def _file() -> Path:
    base = Path.home() / ".pp6kit"
    base.mkdir(parents=True, exist_ok=True)
    return base / "query_saved.json"


def load() -> list[dict]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except Exception:
        return []
    items = data.get("items") if isinstance(data, dict) else data
    return [x for x in (items or []) if isinstance(x, dict) and x.get("sql")]


def add(question: str, sql: str, note: str = "") -> dict:
    """存一条。同 SQL 只留一条（问句可以不同），新的排最前。"""
    q = (question or "").strip()
    s = (sql or "").strip()
    if not q or not s:
        raise ValueError("问题和 SQL 都要有")

    items = load()
    items = [x for x in items if x.get("sql") != s[:MAX_SQL_CHARS]]
    item = {
        "ts": time.strftime("%Y-%m-%d %H:%M"),
        "question": q[:MAX_Q_CHARS],
        "sql": s[:MAX_SQL_CHARS],
        "note": (note or "").strip()[:200],
    }
    items.insert(0, item)
    if len(items) > MAX_ITEMS:
        # 收藏不该静默挤掉旧的：超上限就拒绝并告诉用户先删
        raise ValueError(f"收藏已满（{MAX_ITEMS} 条），请先删掉不用的")
    _write(items)
    return {"ok": True, "item": item, "total": len(items)}


def remove(ts: str) -> dict:
    """按时间戳删一条（ts 是列表里唯一的键，避免用下标在并发下删错）。"""
    items = load()
    rest = [x for x in items if x.get("ts") != ts]
    if len(rest) == len(items):
        raise ValueError("这条收藏不存在或已被删除")
    _write(rest)
    return {"ok": True, "total": len(rest)}


def clear() -> None:
    try:
        _file().unlink()
    except FileNotFoundError:
        pass


def _write(items: list[dict]) -> None:
    """原子写：先写 .tmp 再 replace，中途断电不会留下半截 JSON。"""
    path = _file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(path)
