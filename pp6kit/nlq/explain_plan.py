"""EXPLAIN 结果的人话解读。

顾问不读执行计划——他们读「全表扫描 12 万行」「没用索引」。这里把
MySQL `EXPLAIN` 的行翻成这种人话，给查询页的「看执行计划」用。

原则：只说能从计划里**确定**的东西。猜的（比如「这个字段该加索引」）
不写——索引建议依赖表上已有的索引分布，猜错比不说更糟。
"""
from __future__ import annotations

# 关注的 Extra 标记 → 人话。顺序即展示顺序。
_EXTRA = [
    ("Using temporary", "建了临时表（分组或去重没吃到索引）"),
    ("Using filesort", "要额外排序（ORDER BY 没吃到索引）"),
    ("Using index", "覆盖索引，不用回表"),
]

# 单条扫描行的成本权重，用来给「量级」结论
_WARN_ROWS = 100_000

_COLS = ["id", "table", "type", "key", "rows", "Extra"]


def _pick(row: dict, *names):
    for n in names:
        if n in row and row[n] not in (None, ""):
            return row[n]
    return ""


def _rows_of(row: dict):
    v = _pick(row, "rows", "ROWS")
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def explain_notes(plan_rows: list[dict]) -> dict:
    """把 EXPLAIN 的行翻成人话。

    plan_rows 是每行一个 dict（列名大小写都认）。返回：
      verdict ——「正常」/「有优化空间」
      notes   —— 每条一句话，按表从上到下
    """
    rows = [r for r in (plan_rows or []) if isinstance(r, dict)]
    if not rows:
        return {"verdict": "", "notes": []}

    notes: list[str] = []
    total = 0
    full_scan = 0

    for i, r in enumerate(rows):
        table = str(_pick(r, "table", "TABLE"))
        access = str(_pick(r, "type", "TYPE")).upper()
        key = str(_pick(r, "key", "KEY"))
        extra = str(_pick(r, "Extra", "extra"))
        n = _rows_of(r)
        total += n

        where = f"第 {i + 1} 步「{table}」" if len(rows) > 1 else f"表「{table}」"

        if access == "ALL":
            full_scan += 1
            notes.append(f"{where}：全表扫描，约 {n:,} 行。")
        elif access in ("INDEX", "RANGE", "REF", "EQ_REF"):
            how = {"INDEX": "扫了整棵索引", "RANGE": "走了索引范围",
                   "REF": "走了索引", "EQ_REF": "走了唯一索引"}[access]
            notes.append(f"{where}：{how}（{key}），约 {n:,} 行。")
        elif access in ("CONST", "SYSTEM"):
            notes.append(f"{where}：常量读取，只 1 行。")
        # 其它 type（如 ALL/子查询变体）不猜，保持沉默比编一句强

        for needle, text in _EXTRA:
            if needle in extra:
                notes.append(f"{where}：{text}。")

    verdict = "正常"
    if full_scan:
        notes.insert(0, f"{full_scan} 张表全表扫描。")
        verdict = "有优化空间"
    if total >= _WARN_ROWS:
        notes.append(f"预计扫描约 {total:,} 行，数据量不小，跑之前心里有数。")

    return {"verdict": verdict, "notes": notes}


def render_markdown(plan_rows: list[dict], verdict: str, notes: list[str]) -> str:
    """拼成回答卡可直接渲染的 Markdown（表格 + 结论）。"""
    lines = [f"**结论：{verdict or '未识别'}**"] if verdict else []
    for n in notes:
        lines.append(f"- {n}")
    if plan_rows:
        lines.append("")
        lines.append("| " + " | ".join(_COLS) + " |")
        lines.append("|" + "---|" * len(_COLS))
        for r in plan_rows:
            cells = []
            for c in _COLS:
                v = _pick(r, c, c.upper(), c.lower())
                cells.append(str(v) if v not in ("", None) else "—")
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
