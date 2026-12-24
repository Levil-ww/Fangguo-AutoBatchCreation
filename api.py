from datetime import datetime, timedelta
from dataclasses import replace
import httpx

ENDPOINT = "https://open.fangguo.com/fgapp/openapi/factory/trade/page"


def fetch(key, day, check, audited=False, stats=None, period=None):
    if not key.isascii() or any(c.isspace() for c in key):
        raise ValueError("只填写 Key，不要带 Bearer 前缀或空格")
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1, milliseconds=-1)
    if period is not None and not audited:
        start, end = period
    rows = {}
    with httpx.Client(timeout=18, headers={"Authorization": "Bearer " + key}) as client:
        for page in range(1, 501):
            check()
            res = client.post(
                ENDPOINT,
                json=dict(
                    pageNo=page,
                    pageSize=100,
                    timeTypeQuery=5 if audited else 1,
                    timeBegin=start.astimezone().isoformat(),
                    timeEnd=end.astimezone().isoformat(),
                ),
            )
            res.raise_for_status()
            data = res.json()
            if data.get("code") not in (0, 200) or not isinstance(
                data.get("data"), list
            ):
                raise ValueError("订单接口返回异常，请检查 Key 和部门权限")
            if stats is not None:
                stats["orders"] = stats.get("orders", 0) + len(data["data"])
            for t in data["data"]:
                for line in t["tradeOrderItems"]:
                    if stats is not None:
                        stats["lines"] = stats.get("lines", 0) + 1
                    infos = line.get("barcodeInfoList")
                    if not infos:
                        codes = line.get("barcode") or []
                        infos = [
                            dict(barcode=c)
                            for c in (codes if isinstance(codes, list) else [codes])
                        ]
                    for info in infos:
                        code = str(info.get("barcode") or "")
                        if not code:
                            continue
                        if code in rows:
                            raise ValueError("接口条码重复，请重新查询")
                        rows[code] = (t, line, info, len(infos))
            if len(data["data"]) < 100:
                return rows
    raise ValueError("超出查询页数限制")


def enrich(items, rows, partners=None, batched=None):
    out = []
    for x in items:
        if x.code not in rows:
            raise ValueError("接口未覆盖待审核条码，无法核对张数和状态")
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
        ok = (
            line.get("shipStatus") is False
            and t.get("cancelStatus") is False
            and not info.get("batchNo")
            and all(
                line.get(k) in (False, 0)
                for k in ["cancelStatus", "lockStatus", "refundStatus"]
            )
            and t.get("dfStatus") not in (4, 5)
        )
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


def verify(batch, rows):
    numbers = {
        str(rows[x.code][2].get("batchNo") or "") for x in batch if x.code in rows
    }
    if len(numbers) != 1 or "" in numbers:
        raise ValueError("批次号未唯一匹配")
    no = numbers.pop()
    if {c for c, (_, _, i, _) in rows.items() if str(i.get("batchNo")) == no} != {
        x.code for x in batch
    }:
        raise ValueError("批次条码集合不一致")
    return no
