from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
from engine import ShiftPlan, shift_schedule, Rule, MIXED_MATERIALS, node_schedule, NODE_DEFAULTS, plan, morning_rules, Store, Item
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
        for minute, expected in [(29, ["A","B","B","C"]), (30, ["A","A","B","B","C"])]:
            batches, _, _ = plan(items, rules, datetime(2026,12,23,10,minute))
            self.assertEqual([x.order for _, b in batches for x in b],expected)

    def test_model_codes(self):
        from order_rows import model_from_row
        for code, expected in [
            ("双面格-定制-裁剪有图-蔓生花;80x130CM剪裁有图喬不用生产", "裁剪有图"),
            ("双面格-定制-定制尺寸-中古大花;31.5x80CM", "定制尺寸"),
            ("吸水皮革-标准-70x180-花漾之约;70x180", "70x180"),
            ("双面格-标准-直径25-蔓生花;直径25", "直径25")]:
            self.assertEqual(model_from_row({"商品编码": code}), expected)
            self.assertEqual(model_from_row({"商品编码": code, "型号": "60x60"}), "60x60")

    def test_cut_only(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        t = datetime(2026, 12, 24, 9, 15)
        def query(r, rows):
            w.erp.counts = (47, 47)
            return [Item(str(i), str(i), "单件", "双面格", "定制", 1, t,
                         model="裁剪有图" if i < 11 else ["定制尺寸","70x180","直径25"][i%3])
                    for i in range(47)]
        w.erp.query.side_effect = query
        statuses = []
        w.result.connect(lambda i, counts, status, detail: statuses.append(status))
        rules = node_schedule([["09:15", "双面格", "单件"]])["09:15"]
        with patch("worker.datetime") as clock:
            clock.now.return_value = t
            w.execute("node", rules, 0, "", 60)
        self.assertIn("可参与 36 张 · 裁剪有图暂缓 11 张", statuses)
        self.assertEqual(w.simulated, {str(i) for i in range(11,47)})
        w.erp.submit.assert_not_called()

    def test_cut_same_order(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        t = datetime(2026,12,24,10,29)
        def query(r, rows):
            w.erp.counts = (1, 2)
            return [Item("o", str(i), "多件", "双面格", "定制", 1, t, model=m, order_total=2)
                    for i,m in enumerate(["定制尺寸", "裁剪有图"])]
        w.erp.query.side_effect = query
        rules = node_schedule([["10:29","双面格","多件"]])["10:29"]
        with patch("worker.datetime") as clock:
            for minute in (29,30):
                clock.now.return_value = t.replace(minute=minute)
                w.execute("node",rules,0,"",60)
        self.assertEqual([[x.code for x in c.args[1]] for c in w.erp.prepare.call_args_list],
                         [["0"],["1"]])
        w.erp.submit.assert_not_called()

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
        now = datetime(2026, 12, 24, 9)
        win.ran_nodes = set()
        win.shift_plan = ShiftPlan(now, shift_schedule([Rule()]), (0, "", "123"), 30)
        win.worker.pause.is_set.return_value = False
        with patch("main.datetime") as clock:
            clock.now.return_value = now
            Window.tick(win)
            Window.tick(win)
        win.start.assert_called_once()
        self.assertEqual(win.start.call_args.args[:2], ("node", (0,"","123")))

    def test_shift_points(self):
        points = shift_schedule([Rule(materials="双面格,pu防水"), Rule(reason="成品"),
                                 Rule(materials="镜面皮革"), Rule(enabled=False)])
        self.assertEqual(list(points), ["09:00","10:30","11:30","13:00","15:00","16:00"])
        mixed = points["09:00"]
        self.assertEqual([(r.reason,r.materials,r.minimum) for r in mixed],
                         [(k, ",".join(MIXED_MATERIALS), 1) for k in ("单件","多件")])
        for point in ("10:30","11:30","15:00"):
            self.assertEqual([r.materials for r in points[point]], ["双面格",""])
        for point in ("13:00","16:00"):
            self.assertEqual(points[point], points["10:30"] + mixed)

    def test_windows(self):
        t = datetime(2026,12,24,8,29)
        def make(now):
            return ShiftPlan(now, shift_schedule([Rule()]), (0,"","123"), 30)
        self.assertEqual(make(t).take(t)[0], "早班")
        self.assertIsNone(make(t).take(t.replace(minute=30)))
        self.assertIsNone(make(t).take(t.replace(hour=9,minute=1)))
        for minute in [0,5,10]:
            late = t.replace(hour=16,minute=minute)
            schedule = make(late)
            self.assertEqual(schedule.take(late)[0],"16:00")
            self.assertIsNone(schedule.take(late))
        self.assertIsNone(make(t).take(t.replace(hour=16,minute=11)))
        self.assertIsNone(make(t).take(t.replace(day=25,hour=9,minute=0)))
