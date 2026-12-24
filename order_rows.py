import re, time

from engine import Item, datetime, MIXED_KIND

URL = "https://fangguo.com/factory/usual/orderReview"
BAD = "作废|锁单|退货|补差价|重做|缺货|缺图|配错素材|印刷原因|退款|取消|异常|冻结|拦截"


def date(s):
    return datetime.strptime(re.sub(r"\s", "", s), "%Y-%m-%d%H:%M:%S")


def model_from_row(row):
    model = (row.get("型号") or "").strip()
    if model not in ("", "-"):
        return model
    parts = (row.get("商品编码") or "").split("-", 3)
    return parts[2].strip() if len(parts) == 4 and parts[1] in ("定制", "标准") else ""


def parse(rows, reason, api_rows=None, partners=None):
    result = []
    seen = {}
    gaps_ = gaps(rows, partners, finished=reason == "成品")
    visible = {}
    for row in rows:
        visible.setdefault(row["订单号"], set()).add(row["条码"].strip())
    for d in rows:
        if not d.get("审核状态"):
            raise ValueError("无法读取审核状态")
        issues = []
        actual = d["单多"] if reason == MIXED_KIND else reason
        if reason == MIXED_KIND and actual not in ("单件", "多件"):
            raise ValueError("单多类型不符")
        for field, expected in (("审核状态", "未审核"), ("挂起状态", actual), ("挂起原因", actual)):
            if field in d and d[field] != expected:
                issues.append(f"{field}为「{d[field] or '空'}」，预期「{expected}」")
        for field, value in d.items():
            match = re.search(BAD, value)
            if match:
                issues.append(f"{field}含「{match.group()}」")
        if reason != "成品" and d["单多"] != actual:
            raise ValueError("单多类型不符")
        if reason == "成品" and d.get("单多") in ("单", "多"):
            d = dict(d, 单多=d["单多"] + "件")
        if reason == "成品" and d["商品类型"] != "成品":
            raise ValueError("成品类型不符")
        deadline = next(
            (
                d.get(k)
                for k in ("最晚发货时间", "发货截止时间", "承诺发货时间")
                if d.get(k)
            ),
            None,
        )
        code = d["条码"].strip()
        if not code or not d["订单号"].strip():
            raise ValueError("条码或订单号缺失")
        if code in seen:
            if seen[code] != d:
                raise ValueError("重复条码对应不同明细")
            continue
        seen[code] = d
        partial = not issues and d["订单号"] in gaps_
        if d["订单号"] in gaps_:
            other = len((partners or {}).get(d["订单号"], {}))
            issues.append(
                f"本筛选命中 {len(visible[d['订单号']])} 个完整条码"
                + (f"，补查 {other} 个" if other else "")
                + f"，网页总件数 {d.get('总件数') or '未知'}，还差 {gaps_[d['订单号']]} 张"
            )
        result.append(
            Item(
                d["订单号"],
                code,
                actual,
                d["材质"],
                d["颜色"],
                1,
                date(d["推送时间"]),
                date(deadline) if deadline and deadline != "-" else None,
                not issues,
                d.get("单多", "") if reason == "成品" else "",
                model_from_row(d),
                "，".join(issues),
                int(d["总件数"]) if d.get("总件数") else None,
                partial,
            )
        )
    if api_rows is not None:
        from api import enrich

        return enrich(result, api_rows, partners)
    return result


def gaps(rows, partners=None, *, finished=False):
    """按订单号返回仍缺的张数：网页总件数 - 本筛选及补查到的完整条码数。"""
    groups = {}
    for d in rows:
        codes, totals = groups.setdefault(d["订单号"], (set(), set()))
        codes.add(d["条码"].strip())
        total = d.get("总件数", "")
        if total:
            totals.add(int(total))
    result = {}
    for order, (codes, totals) in groups.items():
        other = (partners or {}).get(order, {})
        if codes.intersection(other):
            raise ValueError("同一完整条码同时出现在生产和成品中")
        if totals and other:
            codes.update(other)
            totals.update(other.values())
        # 货架成品独立入批，整单中还可能包含其他生产商品。
        if finished and len(totals) == 1 and len(codes) < next(iter(totals)):
            continue
        if totals and totals != {len(codes)}:
            result[order] = max(max(totals) - len(codes), 0)
    return result


def incomplete_orders(rows, partners=None):
    return set(gaps(rows, partners))


def incomplete(rows):
    return len(incomplete_orders(rows))
