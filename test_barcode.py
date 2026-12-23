from unittest import TestCase
from order_rows import parse, incomplete, gaps
from engine import plan, Rule, count
from datetime import datetime


class BarcodeTests(TestCase):
    def setUp(self):
        self.d = [
            dict(
                订单号="A",
                条码=str(code),
                材质="双面格",
                颜色="标准",
                单多="多件",
                总件数="3",
                推送时间="2026-12-22 16:09:45",
                审核状态="未审核",
                挂起状态="多件",
            )
            for code in (101, 102)
        ]

    def plan(self):
        items = parse(self.d, "多件")
        return plan(items, [Rule(reason="多件", minimum=1)], datetime(2026, 12, 22, 16))

    def test_partial(self):
        self.assertEqual(incomplete(self.d), 1)
        self.assertEqual(count(parse(self.d, "多件")), 2)
        self.assertEqual(self.plan(), ([], [], ["A"]))

    def test_complete(self):
        self.d.append(dict(self.d[0], 条码="103"))
        self.d.append(dict(self.d[0]))
        self.assertEqual(incomplete(self.d), 0)
        batches, waiting, skipped = self.plan()
        self.assertEqual(count(batches[0][1]), 3)

    def test_conflict(self):
        self.d.append(dict(self.d[0], 订单号="B"))
        with self.assertRaises(ValueError):
            self.plan()

    def test_gaps(self):
        self.assertEqual(gaps(self.d), {"A": 1})
        self.assertEqual(gaps(self.d, {"A": {"900": 3}}), {})
        item = parse(self.d, "多件")[0]
        self.assertTrue(item.partial)
        self.assertIn("还差 1 张", item.exclusion)
