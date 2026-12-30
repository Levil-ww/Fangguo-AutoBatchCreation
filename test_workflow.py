from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from engine import Item, Rule, Store, plan
from worker import Worker, select_batches


class Workflow(TestCase):
    def setUp(self):
        self.w = Worker(None)
        self.db = self.w.store = Store(":memory:")
        self.addCleanup(self.db.db.close)
        self.now = datetime.now().replace(hour=12)
        self.day = str(self.now.date())
        self.a = Item("O", "a", "单件", "双面格", "标准", 1, self.now)
        self.b = replace(self.a, code="b")
        self.c = replace(self.a, code="c", order="Q")
        self.rule = Rule(minimum=2)
        self.scope = ("F", (self.day, self.day))
        self.w.factory_id = "F"
        self.w.erp = Mock(scope={"factory": "F", "dates": self.scope[1]})
        self.w.erp.query.return_value = [self.a, self.b]
        self.line = dict(barcode="a,b", num=2, shipStatus=False, batchNo="",
                         cancelStatus=False, lockStatus=False, refundStatus=0)
        self.w.erp.call.return_value = {"rows": [dict(tid="O", num=2, cancelStatus=False,
                                                      tradeOrderItems=[self.line])]}

    def record(self, status="已核实"):
        job = self.db.record(self.rule, [self.a, self.b], factory="F")
        if status != "待核实":
            self.db.finish(job, "N", "程序建批")
            self.db.db.execute("update history set status=? where id=?", (status, job))
            self.db.db.commit()
        return self.db.history()[0]

    def test_missing_snapshot_requires_positive_review(self):
        record = self.record()
        self.db.put("latest_batch_list", dict(factory="F", day=self.day, rows=[], started=self.day+" 23:59:59"))
        self.assertIn(record[0], self.db.review_candidates())
        self.assertEqual(self.db.blocked(), {"a", "b"})
        self.w.erp.query.return_value = [self.a]
        with self.assertRaises(ValueError):
            self.w.recover(record, self.scope)
        self.assertEqual(self.db.blocked(), {"a", "b"})
        self.assertEqual(self.db.history()[0], record)

    def test_old_dissolved_batch_stays_recoverable(self):
        record = self.record("已创建后解散")
        self.db.prune_history(self.now.date() + timedelta(days=10))
        self.assertEqual(self.db.history(), [record])
        self.w.recover(record, self.scope)
        self.assertFalse(self.db.blocked())

    def test_release_and_audit(self):
        record = self.record("已创建后解散")
        self.db.remember_query(self.now, "F", False, [self.a, self.b])
        self.w.recover(record, self.scope)
        self.assertFalse(self.db.blocked())
        self.assertEqual(self.db.history()[0][2:4], ("已解散并解锁", "N"))
        self.assertIn("released_at", self.db.history()[0][4])
        self.assertIn("解散", self.db.overview(self.day, False)[0][7])
        self.assertFalse(self.db.review_candidates())
        self.w.erp.submit.assert_not_called()

    def test_fail_closed(self):
        record = self.record()
        for field, value in [("shipStatus", True), ("lockStatus", True), ("refundStatus", 1),
                             ("batchNo", "N"), ("batchNo", None), ("barcode", "a,c")]:
            with self.subTest(field=field), patch.dict(self.line, {field: value}):
                with self.assertRaises(ValueError):
                    self.w.recover(record, self.scope)
                self.assertEqual(self.db.blocked(), {"a", "b"})
        with self.assertRaises(ValueError):
            self.w.recover(record, ("X", self.scope[1]))
        self.db.db.execute("update reserved set job=null where code='a'")
        self.db.db.commit()
        with self.assertRaises(ValueError):
            self.w.recover(record, self.scope)
        self.assertEqual(self.db.history()[0], record)
        self.assertEqual(self.db.blocked(), {"a", "b"})

    def test_pending_only_verifies(self):
        record = self.record("待核实")
        with patch("factory_lookup.verify", return_value="Verified"):
            self.w.recover(record, self.scope)
        self.assertEqual(self.db.history()[0][2:4], ("已核实", "Verified"))
        self.assertEqual(self.db.blocked(), {"a", "b"})

    def test_reasons_and_refresh(self):
        notes = {}
        items = [self.a, replace(self.c, material="未知")]
        batches, waiting, _ = plan(items, [self.rule], self.now, notes=notes)
        self.w.remember_plan(self.now, items, batches, notes, 1)
        rows = {x[3]: x for x in self.db.overview(self.day, False)}
        self.assertEqual(rows["a"][1], "未入批")
        self.assertIn("最低 2 张", rows["a"][7])
        self.assertIn("未匹配", rows["c"][7])
        self.assertEqual(rows["c"][1], "异常或暂缓")
        self.db.remember_query(self.now, "F", False, [self.a], notes={"a":"人工跳过本批"})
        self.assertIn("人工跳过本批", [x[7] for x in self.db.overview(self.day, False)])

    def test_edit_plan(self):
        batches = [(0, [self.a, self.b, self.c]), (0, [replace(self.c, code="d")])]
        picked, omitted = select_batches(batches, [self.rule], [(1, 1), (0, 2)], self.now)
        self.assertEqual(picked, [batches[1], (0, [self.a, self.b])])
        self.assertEqual(omitted, [self.c])
        self.assertFalse(select_batches(batches, [self.rule], [(0, 1), (1, 0)], self.now)[0])
        with self.assertRaises(ValueError):
            select_batches(batches, [self.rule], [(0, 2), (0, 2)], self.now)

    def test_plan_dialog(self):
        from main import QApplication, QDialog, QDialogButtonBox, QTimer, QTableWidget, Window
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                w.mode.setCurrentIndex(1)
                w.plan_check.setChecked(True)
                with patch.object(w.worker.queue, "put") as enqueue:
                    w.start("run")
                    self.assertTrue(enqueue.call_args.args[0][5])
                    w.done(True)
                def edit():
                    dialog = app.activeModalWidget()
                    if isinstance(dialog, QDialog):
                        dialog.findChild(QTableWidget).cellWidget(0, 3).setValue(2)
                        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
                QTimer.singleShot(50, edit)
                w.review_plan(([(0, [self.a, self.b, self.c])], [self.rule], self.now))
                self.assertEqual(w.worker.selection, [(0, 2)])
            finally:
                w.busy = False
                w.close()
                w.store.db.close()
