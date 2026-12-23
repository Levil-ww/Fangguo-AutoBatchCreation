import re, time

from engine import Item, datetime

URL = "https://fangguo.com/factory/usual/orderReview"
BAD = "作废|锁单|退货|补差价|重做|缺货|缺图|配错素材|印刷原因|退款|取消|异常|冻结|拦截"


def date(s):
    return datetime.strptime(re.sub(r"\s", "", s), "%Y-%m-%d%H:%M:%S")


def parse(rows, reason, api_rows=None):
    result = []
    seen = {}
    pending = incomplete_orders(rows)
    for d in rows:
        if not d.get("审核状态"):
            raise ValueError("无法读取审核状态")
        issues = []
        for field, expected in (("审核状态", "未审核"), ("挂起状态", reason), ("挂起原因", reason)):
            if field in d and d[field] != expected:
                issues.append(f"{field}为「{d[field] or '空'}」，预期「{expected}」")
        for field, value in d.items():
            match = re.search(BAD, value)
            if match:
                issues.append(f"{field}含「{match.group()}」")
        if reason != "成品" and d["单多"] != reason:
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
        if d["订单号"] in pending:
            issues.append(f"整单未齐或件数冲突，网页总件数 {d.get('总件数') or '未知'}")
        result.append(
            Item(
                d["订单号"],
                code,
                reason,
                d["材质"],
                d["颜色"],
                1,
                date(d["推送时间"]),
                date(deadline) if deadline and deadline != "-" else None,
                not issues,
                d.get("单多", "") if reason == "成品" else "",
                d.get("型号", ""),
                "，".join(issues),
            )
        )
    if api_rows is not None:
        from api import enrich

        return enrich(result, api_rows)
    return result


def incomplete_orders(rows):
    groups = {}
    for d in rows:
        codes, totals = groups.setdefault(d["订单号"], (set(), set()))
        codes.add(d["条码"].strip())
        total = d.get("总件数", "")
        if total:
            totals.add(int(total))
    return {
        key
        for key, (codes, totals) in groups.items()
        if totals and totals != {len(codes)}
    }


def incomplete(rows):
    return len(incomplete_orders(rows))
