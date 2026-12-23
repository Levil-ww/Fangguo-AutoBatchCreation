from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
from engine import node_schedule, NODE_DEFAULTS, plan, morning_rules, Store, Item
from order_rows import parse
from worker import Worker


class Nodes(TestCase):
    def test_model(self):
        rows = [dict(订单号=order, 条码=str(i), 材质="双面格", 颜色=color,
                     型号=model, 单多="多件", 推送时间="2026-12-23 08:00:00",
                     审核状态="未审核", 挂起状态="多件")
                for i,(order, color, model) in enumerate([
                    ("A","标准","标准"), ("A","定制","裁剪有图"),
                    ("B","标准","定制"), ("B","定制","标准"), ("C","标准","")])]
        items = parse(rows, "多件")
        rules = node_schedule([["10:29,10:30", "双面格", "多件"]])["10:29"]
        for minute, expected in [(29, ["B","B"]), (30, ["A","A","B","B","C"])]:
            batches, _, _ = plan(items, rules, datetime(2026,12,23,10,minute))
            self.assertEqual([x.order for _, b in batches for x in b],expected)

    def test_options(self):
        self.assertEqual(node_schedule(NODE_DEFAULTS), {})
        rules = node_schedule([["12:15", "pu防水", "单件和多件"],
                               ["12:15","吸水皮革","成品"]])["12:15"]
        self.assertEqual([(r.reason,r.materials,r.colors) for r in rules],
                         [("单件","pu防水",""),("多件","pu防水",""),("成品","","")])
        for entries in [[["12:10","浴室吸水科技布,浴室吸水植绒","单件"]],
                        [["24:60","pu防水","多件"]],
                        [["10:30,10:30","双面格","单件"]]]:
            with self.assertRaises(ValueError):
                node_schedule(entries)

    def test_no_resubmit(self):
        worker = Worker(None)
        worker.store = Store(":memory:")
        self.addCleanup(worker.store.db.close)
        worker.erp = Mock()
        worker.erp.counts = (1,1)
        now = datetime.now()
        def query(*args):
            worker.erp.counts = (1,1)
            return [Item("a","a","单件","pu防水","定制",1,now,model="定制")]
        worker.erp.query.side_effect = query
        rules = node_schedule([["13:01","pu防水","单件"]])["13:01"]
        for _ in range(2):
            worker.execute("node",rules,2,"",60)
        worker.erp.prepare.assert_called_once()
        worker.erp.release.assert_called_once()
        worker.erp.submit.assert_not_called()
        self.assertEqual(worker.store.db.execute("select status from history").fetchall(),[("模拟",)])
        self.assertFalse(worker.store.blocked())

    def test_timer(self):
        from main import Window
        win = Mock()
        win.busy = False
        win.schedule = None
        win.node_factory = "123"
        win.node_day = datetime.now().date()
        win.nodes = node_schedule([["00:00","浴室吸水植绒","单件"]])
        win.worker.pause.is_set.return_value = False
        Window.tick(win)
        Window.tick(win)
        win.start.assert_called_once()
        self.assertEqual(win.start.call_args.args[:2], ("node", (0,"","123")))
