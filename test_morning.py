from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
from engine import Item, Store, morning_rules, plan, shift_action
from worker import Worker

now = datetime.now()


def singles(material, n):
    return [Item(material+str(i), material+str(i), "单件", material, "标准", 1, now, model="标准")
            for i in range(n)]


class Morning(TestCase):
    def test_standard_only_and_layout(self):
        from dataclasses import replace
        from engine import Rule, MIXED_KIND
        rules = morning_rules()
        custom = [replace(singles(m, 1)[0], color="定制", model="定制尺寸")
                  for m in ("吸水皮革", "双面格", "防辣椒油")]
        self.assertEqual(plan(custom, rules, now)[0], [])
        self.assertEqual([r.layout for r in rules], ["生产", "生产", "货架成品", "货架成品"])
        for kind in ("单件", "多件", MIXED_KIND):
            self.assertEqual(Rule(reason=kind).layout, "生产")

    def test_morning_threshold(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        w.erp.empty_reason = ""
        t = now.replace(hour=8, minute=15)
        def query(rule, rows):
            result = singles("吸水皮革", 2) if rule.materials == "吸水皮革" else []
            w.erp.counts = len(result), len(result)
            return result
        w.erp.query.side_effect = query
        with patch("worker.datetime") as clock:
            clock.now.return_value = t
            w.execute("morning", morning_rules(), 0, "", 60, morning_minimum=3)
            self.assertTrue(w.waiting_morning)
            w.erp.prepare.assert_not_called()
            w.execute("morning", morning_rules(), 0, "", 60, morning_minimum=2)
            self.assertFalse(w.waiting_morning)
            self.assertEqual(w.erp.prepare.call_count, 2)
            w.erp.submit.assert_not_called()

    def test_split(self):
        for n, expected in [(0, []), (1, [1]), (2, [1,1]), (150, [75,75]),
                            (165, [83,82]), (196, [98,98]), (201, [67,67,67])]:
            batches, waiting, skipped = plan(singles("吸水皮革", n), morning_rules(), now)
            self.assertEqual([len(b) for _, b in batches], expected)
            self.assertFalse(waiting or skipped)

    def test_simulation_plans_before_first_pick(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        def query(r, rows):
            if r.reason == "成品":
                data = [Item(r.finished_kind, r.finished_kind, "成品", "双面格",
                             "标准", 1, now, kind=r.finished_kind, model="标准")]
            else:
                data = singles(r.materials.split(",")[0], 188 if r.materials == "吸水皮革" else 120)
            w.erp.counts = len(data), len(data)
            return data
        w.erp.query.side_effect = query
        w.erp.prepare.side_effect = ValueError("控件不可用")
        results = {}
        w.finished_rows.connect(lambda i, rows: results.update({i: rows}))
        with self.assertRaisesRegex(ValueError, "控件不可用"):
            w.execute("morning", morning_rules(), 0, "", 60)
        self.assertEqual([row[1][1] for rows in results.values() for row in rows],
                         [94, 94, 60, 60, 1, 1])
        self.assertEqual(results[0][0][2], "模拟异常")
        self.assertEqual(results[3][0][2], "已计划")
        w.erp.submit.assert_not_called()

    def test_flow(self):
        events = []
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        w.lookup = Mock(return_value={})
        def query(r, rows):
            events.append(r.reason)
            if r.reason == "成品":
                result = [Item("m","a","成品","双面格","定制",1,now,kind="多件",model="定制"),
                          Item("m","b","成品","吸水皮革","标准",1,now,kind="多件",model="定制"),
                          Item("s","c","成品","防辣椒油","定制",1,now,kind="单件",model="标准")]
                result = [x for x in result if r.matches(x)]
            elif r.materials == "吸水皮革":
                result = singles("吸水皮革", 165)
            else:
                result = singles("双面格",150) + singles("防辣椒油",8)
            w.erp.counts = len({x.order for x in result}), len(result)
            return result
        def submit(b, key):
            events.append((b[0].kind,len(b)))
            return str(len(events))
        w.erp.query.side_effect = query
        w.erp.submit.side_effect = submit
        with patch("worker.api.fetch", return_value={}):
            w.execute("morning", morning_rules(), 2, "dummy", 60)
        self.assertEqual(events, ["单件","单件",("",83),("",82),("",79),("",79),
                                  "成品","成品",("单件",1),("多件",2)])
        self.assertEqual(len(w.store.blocked()),326)

class Startup(TestCase):
    def test_saved_factory_and_preview(self):
        import tempfile
        from pathlib import Path
        from main import QApplication, Window
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            window = Window(Path(folder))
            try:
                window.worker.factory_id = "123"
                window.set_session("已登录")
                clock = patch("main.datetime").start()
                self.addCleanup(patch.stopall)
                clock.now.return_value = datetime(2026,12,24,8,45)
                window.start = Mock()
                window.auto_pending = True
                window.startup()
                window.startup()
                window.start.assert_not_called()
                self.assertIsNone(window.daily)
                window.browser = Mock()
                window.boot.click()
                self.assertEqual(window.store.get("boot_factory", ""), "123")
                window.mode.setCurrentIndex(2)
                window.auto_pending = True
                window.startup()
                window.start.assert_not_called()
                self.assertEqual(window.daily.boot, (0, "", "123"))
                self.assertEqual(window.trigger.currentText(), "定时执行")
                window.stop()
                window.boot.click()
                self.assertEqual(window.store.get("boot_factory", ""), "")
                self.assertEqual(window.store.get("boot_secret", ""), "")
                window.browser = None
            finally:
                window.close()
                window.store.db.close()
