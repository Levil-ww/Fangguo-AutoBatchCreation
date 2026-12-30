from datetime import datetime
from dataclasses import replace


class MissingBarcodes(ValueError):
    pass


def available(row):
    t, line, info, _ = row
    return (
        line.get("shipStatus") is False
        and t.get("cancelStatus") is False
        and not info.get("batchNo")
        and all(
            line.get(k) in (False, 0)
            for k in ["cancelStatus", "lockStatus", "refundStatus"]
        )
        and t.get("dfStatus") not in (4, 5)
    )


def enrich(items, rows, partners=None, batched=None):
    items = list(items)
    codes = {x.code for x in items}
    missing = codes.difference(rows)
    if missing:
        raise MissingBarcodes(
            f"网页待审 {len(codes)} 码，工厂端共返回 {len(rows)} 码，未覆盖 {len(missing)} 码。"
            "请核对登录工厂、推单日期及订单同步情况。"
        )
    out = []
    for x in items:
        t, line, info, n = rows[x.code]
        if str(t["tid"]) != x.order:
            raise ValueError("订单与条码不一致")
        qty = 1
        due = t.get("lastLogisticsTime")
        deadline = (
            datetime.fromisoformat(due).astimezone().replace(tzinfo=None)
            if due
            else x.deadline
        )
        ok = available(rows[x.code])
        out.append(
            replace(x, qty=qty, deadline=deadline, ok=x.ok and ok, partial=x.partial and ok)
        )
    totals = {}
    for x in out:
        totals[x.order] = totals.get(x.order, 0) + x.qty
    checked = []
    for x in out:
        expected = int(rows[x.code][0]["num"])
        actual = totals[x.order] + len((partners or {}).get(x.order, {}))
        if x.reason == "成品":
            valid = actual <= expected
        else:
            # 生产侧只核对应产量：总件数减去已建批或补查到的成品张数。
            valid = actual == expected - (batched or {}).get(x.order, 0)
        checked.append(replace(x, ok=x.ok and valid))
    return checked


def verify_codes(pairs, rows):
    expected = {code: order for order, code in pairs}
    if not expected or len(expected) != len(pairs) or not all(expected):
        raise ValueError("计划为空或条码重复")
    numbers = set()
    for code, order in expected.items():
        if code not in rows or str(rows[code][0].get("tid") or "") != order:
            raise ValueError(f"订单或条码未匹配：{order} / {code}")
        numbers.add(str(rows[code][2].get("batchNo") or "").strip())
    if len(numbers) != 1 or "" in numbers:
        raise ValueError("批次号未唯一匹配")
    no = numbers.pop()
    actual = {c for c, (_, _, info, _) in rows.items()
              if str(info.get("batchNo") or "").strip() == no}
    if actual != expected.keys():
        raise ValueError("批次条码集合不一致")
    return no


def verify(batch, rows):
    return verify_codes([(x.order, x.code) for x in batch], rows)


class SelectionChanged(ValueError):
    """提交前复核不一致，必须先撤销勾选。"""


def recheck_selection(batch, before, after):
    """等待人工确认期间，订单状态、件数或已建批情况变化时撤销。"""
    def state(row):
        trade, line, info, _ = row
        return (str(trade.get("tid")), trade.get("source_tid"), trade.get("num"), trade.get("cancelStatus"),
                trade.get("dfStatus"), trade.get("lastLogisticsTime"), line.get("shipStatus"),
                line.get("cancelStatus"), line.get("lockStatus"), line.get("refundStatus"),
                info.get("batchNo"))
    orders = {x.order for x in batch}
    def relevant(rows):
        return {code: state(row) for code, row in rows.items() if str(row[0].get("tid")) in orders}
    if any(x.code not in after or str(after[x.code][0].get("tid")) != x.order for x in batch) or relevant(before) != relevant(after):
        raise SelectionChanged("确认期间订单状态或条码变化，请重新查询")
