"""工厂端订单查询。只接受明确的明细状态，批次号由条码详情独立核实。"""
from datetime import datetime
import api


class FactoryRows(dict):
    """一次网页查询的复核结果。每次重新勾选或确认必须重新获取。"""


def read_orders(trades, requested):
    rows = FactoryRows()
    seen = set()
    for t in trades:
        order = t.get("tid")
        if order not in requested:
            continue
        if order in seen or type(t.get("num")) is not int or t["num"] <= 0:
            raise ValueError("工厂端订单重复或总件数无效")
        if type(t.get("cancelStatus")) is not bool:
            raise ValueError("工厂端缺少订单作废状态")
        seen.add(order)
        due = t.get("lastLogisticsTime")
        if due is not None:
            if type(due) not in (int, float) or not 1e12 <= due < 5e12:
                raise ValueError("工厂端发货截止时间异常")
            t = dict(t, lastLogisticsTime=datetime.fromtimestamp(due / 1000).astimezone().isoformat())
        for line in t["tradeOrderItems"]:
            if (any(type(line.get(k)) is not bool for k in ("cancelStatus", "lockStatus", "shipStatus"))
                    or type(line.get("refundStatus")) not in (bool, int)):
                raise ValueError("工厂端缺少明细作废、锁单、发货或退款状态")
            codes = [c.strip() for c in (line.get("barcode") or "").split(",")]
            if not all(codes) or len(codes) != line.get("num"):
                raise ValueError("工厂端明细条码与件数不符")
            if not isinstance(line.get("batchNo"), str) or line["batchNo"] != line["batchNo"].strip():
                raise ValueError("工厂端明细缺少批次字段")
            for code in codes:
                if code in rows:
                    raise ValueError("工厂端条码重复")
                # 多码共用一个非空字段时，保守排除整行，不用它证明提交成功。
                rows[code] = (t, line, {"batchNo": line["batchNo"].strip()}, len(codes))
    return rows


def lookup(erp, orders):
    result = FactoryRows()
    ids = sorted(set(orders))
    for i in range(0, len(ids), 20):
        erp.check()
        part = ids[i:i+20]
        trades = erp.call("factoryLookup", kind="orders", values=part)["rows"]
        rows = read_orders(trades, set(part))
        if result.keys() & rows.keys():
            raise ValueError("工厂端分组查询返回重复条码")
        result.update(rows)
    return result


def verify(erp, batch):
    erp.check()
    first = batch[0]
    found = erp.call("factoryLookup", kind="code", values=[first.code])["rows"]
    if len(found) != 1 or found[0].get("barCode") != first.code or not found[0].get("tid"):
        raise ValueError("工厂端未唯一匹配首条码")
    number = found[0].get("batchNo")
    if not isinstance(number, str) or not number.strip():
        raise ValueError("工厂端尚未返回批次号")
    erp.check()
    lines = erp.call("factoryLookup", kind="batch", values=[number])["rows"]
    rows = {}
    for line in lines:
        code = line.get("barCode")
        if not code or code in rows or line.get("batchNo") != number:
            raise ValueError("批次详情条码重复或批次号不一致")
        rows[code] = (line, {}, line, 1)
    expected = {x.code: x.order for x in batch}
    if len(expected) != len(batch) or expected.keys() != rows.keys():
        raise ValueError(f"批次 {number} 计划 {len(batch)} 码，实际 {len(rows)} 码，"
                         f"缺 {len(expected.keys()-rows.keys())} 码，多 {len(rows.keys()-expected.keys())} 码")
    if rows[first.code][0].get("tid") != found[0]["tid"]:
        raise ValueError("首条码的订单号在核验期间发生变化")
    # 条码详情可能显示子订单号，只有同码的订单明细能证明归属。
    different = {code: order for code, order in expected.items() if rows[code][0].get("tid") != order}
    if different:
        details = lookup(erp, different.values())
        for code, order in different.items():
            child = rows[code][0].get("tid")
            if (not child or code not in details or details[code][0]["tid"] != order
                    or details[code][1].get("tid") != child):
                raise ValueError(f"批次 {number} 的条码与主子订单归属不一致")
            rows[code] = ({"tid": order}, {}, rows[code][2], 1)
    return api.verify(batch, rows)
