from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from daily_plan import DailyPlan, defaults, task, resolve
from engine import Store, Rule, MIXED_KIND, shift_schedule
from worker import Worker

NOW = datetime(2026, 12, 25, 8, 0)


class DailyTests(TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def plan(self, tasks, mode=0, factory="123"):
        return DailyPlan(self.store, tasks, (mode, "", factory))

    def test_default_rules(self):
        rules = [Rule(materials="双面格"), Rule(reason="成品")]
        points = shift_schedule(rules)
        for t in defaults()[1:]:
            self.assertEqual(resolve(t, rules), points[t["start"]])
        self.assertEqual(resolve(task("成品", "09:00", 4), rules)[0].reason, "成品")
        t = task("自定义", "09:00", 5)
        t["custom"] = [["pu防水", "单件和多件"], ["双面格", "单件"]]
        self.assertEqual([r.reason for r in resolve(t, rules)], [MIXED_KIND, "单件"])

    def test_morning_starts_without_threshold_before_cutoff(self):
        tasks = defaults()
        self.assertEqual(tasks[0]["kind"], 3)
        self.assertEqual(self.plan(tasks).take(NOW.replace(minute=29)), tasks[0])
        self.assertIsNone(self.plan(tasks).take(NOW.replace(minute=30)))

    def test_minimum_and_skip(self):
        t = dict(defaults()[0], kind=1)
        t["interval"] = 5
        p = self.plan([t])
        self.assertEqual(p.take(NOW), t)
        p.claim(t, NOW)
        p.finish(t, NOW, True, waiting=True)
        self.assertIsNone(p.take(NOW.replace(minute=4)))
        self.assertEqual(p.take(NOW.replace(minute=5)), t)
        self.assertIsNone(p.take(NOW.replace(minute=30)))
        self.assertIn("已跳过", p.status(t, NOW))

    def test_force_and_carry(self):
        t = task("尾班", "08:00", 1, 2, "08:30")
        p = self.plan([t])
        p.claim(t, NOW)
        p.finish(t, NOW.replace(minute=29, second=58), True, waiting=True)
        self.assertEqual(p.take(NOW.replace(minute=30)), t)
        early, pu = defaults()[:2]
        early.update(kind=1, carry=True)
        p = self.plan([early, pu])
        self.assertIsNone(p.take(NOW.replace(minute=30)))
        later = NOW.replace(hour=9)
        self.assertEqual(p.take(later), early)
        p.claim(early, later)
        self.assertEqual(p.take(later + timedelta(minutes=3)), pu)

    def test_restart_and_day(self):
        tasks = [task("甲", "08:00", 1)]
        t = tasks[0]
        p = self.plan(tasks, 1)
        self.assertTrue(p.claim(t, NOW))
        self.assertIsNone(self.plan(tasks, 2).take(NOW))
        p.finish(t, NOW, True)
        self.assertIsNone(self.plan(tasks, 1).take(NOW))
        self.assertEqual(self.plan(tasks, 0).take(NOW), t)
        self.assertEqual(self.plan(tasks, 1, "456").take(NOW), t)
        self.assertEqual(p.take(NOW + timedelta(days=1)), t)

    def test_window_and_simultaneous(self):
        a, b = task("甲", "08:00", 1), task("乙", "08:00", 2)
        p = self.plan([a,b,dict(a, enabled=False)])
        self.assertEqual(p.take(NOW), a)
        p.claim(a, NOW)
        self.assertEqual(p.take(NOW.replace(minute=2)), b)
        t = defaults()[-1]
        self.assertEqual(self.plan([t]).take(NOW.replace(hour=16,minute=10)), t)
        self.assertIsNone(self.plan([t]).take(NOW.replace(hour=16,minute=11)))

    def test_afternoon_probe(self):
        w = Worker(None)
        w.store, w.erp = self.store, Mock()
        w.erp.query.return_value = []
        with patch("worker.datetime") as clock:
            clock.now.return_value = NOW.replace(hour=15)
            w.execute("node", [Rule()], 0, "", 60, morning_minimum=5, deadline="16:00", scheduled=True)
            self.assertTrue(w.waiting_morning)
            w.erp.query.assert_called_once()
            w.erp.submit.assert_not_called()

    def test_editor_persistence(self):
        from main import QApplication, Window
        from plan_dialog import PlanDialog
        from PySide6.QtCore import Qt
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                def edit(dialog):
                    dialog.table.item(1,0).setCheckState(Qt.Unchecked)
                    dialog.commit()
                    return dialog.result()
                with patch.object(PlanDialog, "exec", edit):
                    w.edit_plan()
                self.assertFalse(w.store.get("daily_tasks", [])[1]["enabled"])
                self.assertEqual(w.trigger.currentIndex(), 2)
                self.assertEqual(w.trigger.count(), 3)
            finally:
                w.close()
                w.store.db.close()
    def test_configured_groups(self):
        pu = defaults()[1]
        self.assertEqual(resolve(pu, [Rule(materials="pu防水", enabled=False)]), [])
        rules = [Rule(materials="pu防水", minimum=7), Rule(reason=MIXED_KIND, materials="双面格")]
        self.assertEqual([(r.materials,r.minimum) for r in resolve(pu, rules)], [("pu防水",7)])
        self.assertEqual(resolve(defaults()[2], rules)[0].materials, "双面格")
        self.assertEqual(resolve(defaults()[0], rules, [Rule(morning=True,target=42)])[0].target,42)

    def test_saved_morning_and_overlap_preview(self):
        from main import QApplication, Window
        from plan_dialog import PlanDialog, edit_morning
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QScrollArea
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                def save(dialog):
                    dialog.findChild(QScrollArea).widget().layout().itemAtPosition(1, 4).widget().setValue(47)
                    dialog.findChild(QScrollArea).widget().layout().itemAtPosition(1, 5).widget().setValue(20)
                    dialog.findChild(QDialogButtonBox).accepted.emit()
                with patch.object(QDialog, "exec", save):
                    edit_morning(w)
                self.assertEqual(w.store.get("morning_rules", [])[0]["target"], 47)
                def move(dialog):
                    grid = dialog.findChild(QScrollArea).widget().layout()
                    grid.itemAtPosition(1, 9).widget().click()
                    grid.itemAtPosition(3, 8).widget().click()
                    dialog.findChild(QDialogButtonBox).accepted.emit()
                with patch.object(QDialog, "exec", move):
                    edit_morning(w)
                saved = w.store.get("morning_rules", [])
                self.assertEqual([r["reason"] for r in saved[:3]], ["单件","多件","单件"])
                self.assertEqual(saved[2]["target"],47)
                self.assertEqual(saved[2]["split_minimum"],20)
                self.assertEqual(saved[0]["materials"],"双面格,防辣椒油")
                w.rules = [Rule(materials="双面格,防辣椒油", cutoff="17:20"), Rule()]
                w.refresh()
                self.assertEqual(w.rt.item(1, 0).text(), "已覆盖")
                d = PlanDialog(w, w.plan_view(), False)
                self.assertIn("47 张", d.details.toPlainText())
                self.assertNotIn("防辣椒油特殊款", d.details.toPlainText())
                d.table.selectRow(2)
                self.assertIn("防辣椒油特殊款", d.details.toPlainText())
                self.assertIn("17:20", d.details.toPlainText())
                self.assertNotIn("17:00", d.details.toPlainText())
            finally:
                w.close()
                w.store.db.close()
