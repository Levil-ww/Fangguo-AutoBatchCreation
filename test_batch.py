import unittest
from unittest.mock import patch, MagicMock
from engine import *
from erp import parse, ERP
from api import enrich, verify, fetch
from playwright.sync_api import sync_playwright

now = datetime(2026, 12, 22, 11, 0)


def item(i, q=1, **kw):
    return Item(str(i), str(i), "单件", "双面格", "标准", q, now, **kw)


def sizes(xs, **kw):
    return [count(b) for _, b in plan(xs, [Rule(**kw)], now)[0]]


class Tests(unittest.TestCase):
    def test_limit(self):
        xs = [item(1, 98), item(2, 5)]
        self.assertEqual(sizes(xs, exceed=True), [103])
        self.assertEqual(sizes(xs, minimum=1), [98, 5])
        self.assertEqual(sizes(xs), [98])

    def test_cutoff(self):
        xs = [item(i, 1) for i in range(237)]
        self.assertEqual(sizes(xs, minimum=50), [100, 100])
        self.assertEqual(sizes(xs, minimum=50, cutoff="11:00"), [100, 100, 37])

    def test_whole(self):
        from dataclasses import replace

        xs = [item(1, 98), item(2, 2), replace(item(3, 3), order="2")]
        self.assertEqual(sizes(xs, minimum=1), [98, 5])

    def test_bad(self):
        from dataclasses import replace

        self.assertEqual(
            sizes(
                [
                    item(1, 40, ok=False),
                    replace(item(2, 40), pushed=now - timedelta(days=1)),
                ]
            ),
            [],
        )

    def test_urgent(self):
        from dataclasses import replace

        xs = [
            item(1, 40),
            replace(item(2, 40), pushed=now - timedelta(minutes=4)),
            item(3, 40, deadline=now),
        ]
        self.assertEqual(
            [x.code for _, b in plan(xs, [Rule()], now)[0] for x in b], ["3", "2", "1"]
        )

    def test_rule(self):
        self.assertEqual(Rule(reason="成品").layout, "货架成品")
        self.assertEqual(len(plan([item(1, 40)] * 2, [Rule(), Rule()], now)[0]), 1)

    def test_pending(self):
        db = Store(":memory:")
        self.addCleanup(db.db.close)
        job = db.record(Rule(), [item(1)])
        with self.assertRaises(sqlite3.IntegrityError):
            db.record(Rule(), [item(1)])
        self.assertEqual(db.pending(), [(job,)])
        db.finish(job, "")
        self.assertFalse(db.blocked())

    def test_zero_codes(self):
        with patch("api.httpx.Client") as c:
            response = c.return_value.__enter__.return_value.post.return_value.json
            for orders in [[], [dict(tradeOrderItems=[dict(barcode=[])])]]:
                stats = {"orders": 0, "lines": 0}
                response.return_value = dict(code=0, data=orders)
                self.assertEqual(fetch("demo", now, lambda: None, stats=stats), {})
                self.assertEqual(stats, dict(orders=len(orders), lines=len(orders)))

    def test_api(self):
        line = dict(
            barcode=["1"],
            num=5,
            shipStatus=False,
            cancelStatus=False,
            lockStatus=False,
            refundStatus=0,
        )
        order = dict(tid="1", num=5, cancelStatus=False, tradeOrderItems=[line])
        with patch("api.httpx.Client") as c:
            c.return_value.__enter__.return_value.post.return_value.json.return_value = dict(
                code=0, data=[order]
            )
            rows = fetch("demo", now, lambda: None)
            self.assertEqual(enrich([item(1)], rows), [item(1, 1, ok=False)])
            line["lockStatus"] = True
            self.assertFalse(enrich([item(1)], rows)[0].ok)
            rows["1"][2]["batchNo"] = "123"
            self.assertEqual(verify([item(1)], rows), "123")
            with self.assertRaises(ValueError):
                verify([item(1), item(2)], rows)

    def test_dom(self):
        with sync_playwright() as p:
            b = p.chromium.launch(channel="msedge")
            e = ERP(None, lambda: None)
            e.p = b.new_page()
            heads = [
                "审核状态",
                "单多",
                "总件数",
                "订单号",
                "条码",
                "材质",
                "颜色",
                "推送时间",
            ]
            data = ["未审核", "单件", 1, 1, 1, "双面格", "标准", now]
            e.p.set_content(
                '全部结果(1条)<div class="el-table"><div class="el-table__header-wrapper"><table><tr>'
                + "".join(f"<th>{s}</th>" for s in heads)
                + '</tr></table></div><div class="el-table__body-wrapper"><table><tr class="el-table__row">'
                + "".join(f"<td>{s}</td>" for s in data)
                + "</tr></table></div></div>"
            )
            self.assertEqual(parse(e.grid(), "单件"), [item(1, order_total=1)])
            b.close()
