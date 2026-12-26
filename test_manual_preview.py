from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from main import Window, QApplication
from daily_plan import DailyPlan


class ManualPreview(TestCase):
    def test_manual_run_only_selects_quantities_in_simulation(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                with patch.object(w.worker.queue, "put") as enqueue, patch("main.datetime") as clock:
                    clock.now.return_value = datetime(2026, 12, 25, 14, 13)
                    self.assertFalse(w.manual_quantity.isChecked())
                    w.start("run")
                    self.assertFalse(enqueue.call_args.args[0][6])
                    enqueue.reset_mock()
                    w.done(True)
                    w.manual_quantity.setChecked(True)
                    for mode in (0, 1, 2):
                        with self.subTest(mode=mode):
                            w.mode.setCurrentIndex(mode)
                            w.start("run")
                            enqueue.assert_called_once()
                            args = enqueue.call_args.args[0]
                            self.assertEqual((args[0], args[2], args[6]), ("run", mode, mode == 0))
                            enqueue.reset_mock()
                            w.done(True)
            finally:
                w.busy = False
                w.close()
                w.store.db.close()

    def test_idle_schedule_accepts_preview(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                w.browser = Mock()
                w.trigger.setCurrentIndex(2)
                w.schedule = 2
                w.daily = plan = DailyPlan(w.store, w.tasks, (0, "", "123"))
                w.lock_schedule(True)
                button = w.execute_button
                with patch.object(w.worker.queue, "put") as enqueue, patch("main.datetime") as clock:
                    clock.now.return_value = datetime(2026,12,25,14,13)
                    button.click()
                    enqueue.assert_called_once()
                    args = enqueue.call_args.args[0]
                    self.assertEqual((args[0], args[2], args[5], args[6]), ("run", 0, "123", False))
                    self.assertTrue(args[-1])
                    self.assertIsNone(w.active_task)
                    self.assertFalse(button.isEnabled())
                    w.done(True)
                    self.assertIs(w.daily, plan)
                    self.assertEqual(w.schedule, 2)
                    self.assertEqual(button.text(), "立即模拟一次")
                    w.pause()
                    button.click()
                    enqueue.assert_called_once()
                    w.pause()
                    w.stop()
                    w.mode.setCurrentIndex(2)
                    w.schedule = 2
                    w.lock_schedule(True)
                    button.click()
                    enqueue.assert_called_once()
            finally:
                w.busy = False
                w.browser = None
                w.close()
                w.store.db.close()

    def test_one_off_isolated_from_schedule(self):
        from engine import Item, Store, node_schedule
        from worker import Worker
        worker = Worker(None)
        worker.store = Store(":memory:")
        self.addCleanup(worker.store.db.close)
        worker.erp = Mock()
        worker.simulated = {"a", "old"}
        now = datetime.now()
        def query(*args):
            worker.erp.counts = (2, 2)
            return [Item(code,code,"单件","pu防水","定制",1,now,model="定制") for code in ("a","b")]
        worker.erp.query.side_effect = query
        rules = node_schedule([["13:01","pu防水","单件"]])["13:01"]
        def select(entries):
            worker.limits = {key: n for key, _, n in entries}
            worker.reply.set()
        worker.quantities.connect(select)
        worker.execute("run",rules,0,"",60,choose=True,extra_preview=True)
        self.assertEqual({item.code for c in worker.erp.prepare.call_args_list for item in c.args[1]}, {"a","b"})
        self.assertEqual(worker.simulated, {"a", "old"})
        worker.erp.prepare.reset_mock()
        worker.execute("node",rules,0,"",60)
        self.assertEqual([item.code for item in worker.erp.prepare.call_args.args[1]], ["b"])
        worker.erp.submit.assert_not_called()
