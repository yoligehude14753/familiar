# 简报卡的容量只限展示（docs/design/agent-execution-contract.md §2 第 5 条、cards-widgets §7）：
# 卡面画得下几条要点、几行几列是版式的事，内容本身一个字都不改——要点、表格全量落进 presentations.data 和全文页，
# 卡上画前 N 条 / 前 N 行，多出来的在全文页里一条不落。
# 这里只算「画多少、还有多少」，不删、不截、不合并；结构性错误（不是 {columns, rows}、某行格子比列名多）
# 由调用方判（tools/widget/__init__.py 的 _letter_table_shape），不在这里——那是渲染不了，不是放不下。
from __future__ import annotations


def _rows(table: dict | None) -> list[list[str]]:
    return [[str(c if c is not None else "") for c in r] for r in (table or {}).get("rows") or [] if isinstance(r, list)]


def _cols(table: dict | None) -> list[str]:
    return [str(c) for c in (table or {}).get("columns") or []]


def _page_note(info: dict, lang: str) -> str:
    """页里那句说明：卡上只画了几条、几行，剩下的都在这一页（内容一字未改）。没超容量就是空串。"""
    zh, out = lang != "en", []
    if info["points_more"] > 0:
        out.append(f"卡片上只显示前 {info['points_shown']} 条要点，还有 {info['points_more']} 条在这一页" if zh
                   else f"The card shows the first {info['points_shown']} points; {info['points_more']} more "
                        f"{'is' if info['points_more'] == 1 else 'are'} on this page")
    if info["table_in_page"]:  # 列多到卡面放不下：整表只在这一页（比「画了 0 行」说得清）
        out.append(f"表格有 {info['cols_total']} 列，卡面放不下，整张表在这一页" if zh
                   else f"The table is {info['cols_total']} columns wide, too wide for the card: the whole table is on this page")
    elif info["rows_more"] > 0:
        out.append(f"卡片上只画了前 {info['rows_shown']} 行，还有 {info['rows_more']} 行在这一页" if zh
                   else f"The card draws the first {info['rows_shown']} rows; {info['rows_more']} more "
                        f"{'is' if info['rows_more'] == 1 else 'are'} on this page")
    if not out:
        return ""
    return ("；".join(out) + "；内容一字未改。") if zh else ("; ".join(out) + "; nothing was changed.")


def fit(points: list[str], table: dict | None, *, card_points: int = 8, card_rows: int = 12, card_cols: int = 6,
        lang: str = "zh") -> tuple[dict, str, dict]:
    """只算展示切分，一个字都不动。返回 (卡面 data 片段, 页里那句说明, 容量说明)。

    data 片段：points（全量）/ points_shown / points_more / table（全量）/ table_shown_rows / table_more / table_in_page；
    容量说明（给模型看，也进工具回包）：{points_total, points_shown, points_more, rows_total, rows_shown, rows_more,
    cols_total, cols_shown, table_in_page, moved_to_page, kept}。
    kept 恒为 True：调用方拿到它就等于「原文全量落库了」，模型不必再删、再并任何一条。"""
    pts = [str(x) for x in points or []]
    cols, rows = _cols(table), _rows(table)
    shown = min(len(pts), max(0, int(card_points)))
    fits_rows = min(len(rows), max(0, int(card_rows)))
    wide = bool(rows) and len(cols) > max(0, int(card_cols))  # 列数超过卡面：横向滚动也看不清，卡上不画表，整表在页里
    rows_shown = 0 if wide else fits_rows
    info = {"points_total": len(pts), "points_shown": shown, "points_more": len(pts) - shown,
            "rows_total": len(rows), "rows_shown": rows_shown, "rows_more": len(rows) - rows_shown,
            "cols_total": len(cols), "cols_shown": min(len(cols), max(0, int(card_cols))) if rows else 0,
            "table_in_page": wide, "kept": True}
    info["moved_to_page"] = {"points": info["points_more"], "rows": info["rows_more"]}
    data: dict = {"points": pts, "points_shown": shown, "points_more": info["points_more"]}
    if rows:
        data |= {"table": {"columns": cols, "rows": rows}, "table_shown_rows": rows_shown, "table_more": info["rows_more"],
                 **({"table_in_page": True} if wide else {})}
    return data, _page_note(info, lang), info


def page_parts(points: list[str], table: dict | None) -> dict:
    """给 chat/report_page.render 的 kwargs：要点、表格都传全量（页里一条不落），并标明这是全文页（页头写总数）。
    列数超卡面时卡上不画表，这里照样全量给——表格只在页里画正是它存在的理由。"""
    return {"points": [str(x) for x in points or []],
            "table": {"columns": _cols(table), "rows": _rows(table)} if _rows(table) else None,
            "page_index": True}
