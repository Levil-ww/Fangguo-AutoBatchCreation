import json
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from engine import Item, Rule, Store, material_summary


def item(code, material):
    return Item(code, code, "单件", material, "标准", 1, datetime.now())


class Materials(TestCase):
    def test_summary(self):
        self.assertEqual(material_summary([item("1", "双面格")]), "双面格")
        self.assertEqual(
            material_summary([item("1", "双面格"), item("2", "吸水皮革")]),
            "双面格、吸水皮革",
        )
        self.assertEqual(
            material_summary([item("1", "吸水皮革"), item("2", "双面格"), item("3", "吸水皮革")]),
            "吸水皮革、双面格",
        )
        self.assertEqual(material_summary([]), "")
        self.assertEqual(material_summary([item("1", "")]), "")

    def test_record_side(self):
        db = Store(":memory:")
        self.addCleanup(db.db.close)
        db.record(Rule(), [item("1", "双面格"), item("2", "吸水皮革")])
        (details,) = db.db.execute("select details from history").fetchone()
        self.assertEqual(json.loads(details)["materials"], "双面格、吸水皮革")

    def test_reason_only_on_write(self):
        db = Store(":memory:")
        self.addCleanup(db.db.close)
        finished = Rule(reason="成品", node=True, minimum=1)
        batch = [item("1", "吸水皮革"), item("2", "双面格")]
        db.record(finished.for_items(batch), batch)
        strap = Rule(reason="成品·吸水皮革、双面格", materials="")
        db.record(strap, [item("3", "吸水皮革")])
        rows = db.db.execute("select details from history order by id").fetchall()
        first, second = [json.loads(details)["rule"] for (details,) in rows]
        self.assertEqual(first["reason"], "成品")
        self.assertEqual(first["batch_materials"], "吸水皮革、双面格")
        self.assertEqual(second["reason"], "成品")


class Records(TestCase):
    def test_startup_and_midnight_refresh_history_filter(self):
        from main import QApplication, Window
        from unittest.mock import patch

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            db = Store(root / "jobs.db")
            now = datetime.now()
            for age in (7, 6, 0):
                job = db.record(Rule(), [item(str(age), "双面格")], "模拟")
                with db.db:
                    db.db.execute("update history set ts=? where id=?",
                                  (str(now - timedelta(days=age))[:19], job))
            db.db.close()
            win = Window(root)
            try:
                win.day.setCurrentIndex(0)
                self.assertEqual(win.day.itemText(0), "全部 · 2 条")
                self.assertEqual(win.ht.rowCount(), 2)
                self.assertEqual(win.day.findData(str(now.date() - timedelta(days=7))), -1)
                with patch("main.datetime") as clock:
                    clock.now.return_value = now + timedelta(days=1)
                    win.busy = True
                    win.tick()
                    self.assertEqual(win.ht.rowCount(), 2)
                    win.busy = False
                    win.tick()
                    self.assertEqual(win.day.itemText(0), "全部 · 1 条")
                    self.assertEqual(win.ht.rowCount(), 1)
                    self.assertEqual(win.day.findData(str(now.date() - timedelta(days=6))), -1)
            finally:
                win.busy = False
                win.close()
                self.assertFalse(win.timer.isActive())
                win.store.db.close()

    def test_seven_local_dates_and_pending_locks(self):
        db = Store(":memory:")
        self.addCleanup(db.db.close)
        today = datetime(2026, 12, 29).date()

        def add(code, status, ts):
            job = db.record(Rule(), [item(code, "双面格")], status)
            with db.db:
                db.db.execute("update history set ts=? where id=?", (ts, job))
            return job

        add("old", "演示", "2026-12-22 23:59:59")
        add("first", "模拟", "2026-12-23 00:00:00")
        add("last", "模拟", "2026-12-29 00:00:00")
        pending = add("pending", "待核实", "2026-12-01 12:00:00")
        self.assertEqual(db.prune_history(today), 1)
        self.assertEqual(db.history_days(), [("2026-12-29", 1), ("2026-12-23", 1), ("2026-12-01", 1)])
        self.assertEqual(db.prune_history(today), 0)
        self.assertEqual(db.pending(), [(pending,)])
        self.assertEqual(db.blocked(), {"pending"})
        db.finish(pending, "")
        self.assertEqual(db.prune_history(today + timedelta(days=1)), 2)
        self.assertEqual(db.history_days(), [("2026-12-29", 1)])
        self.assertFalse(db.blocked())

    def test_expired_verified_lock_survives_job_reuse_and_split_order(self):
        db = Store(":memory:")
        self.addCleanup(db.db.close)
        today = datetime.now().date()
        part = replace(item("A", "双面格"), reason="成品", order_total=2)
        job = db.record(Rule(), [part], factory="F")
        db.finish(job, "001")
        db.prune_history(today + timedelta(days=7))
        self.assertFalse(db.history())
        self.assertEqual(db.verified_parts("F")["成品"], {"A": {"A": 2}})
        self.assertFalse(db.verified_parts("G")["成品"])
        new = db.record(Rule(), [item("B", "双面格")])
        db.finish(new, "")
        self.assertEqual(db.blocked(), {"A"})
        other = db.record(Rule(), [replace(part, reason="多件", code="C")], factory="F")
        db.finish(other, "002")
        db.prune_history(today + timedelta(days=7))
        self.assertFalse(db.verified_parts("F")["成品"])
        self.assertEqual(db.blocked(), {"A", "C"})

    def test_history_column(self):
        from main import QApplication, Qt, Window
        from PySide6.QtWidgets import QHeaderView

        app = QApplication.instance() or QApplication([])
        now = datetime.now()
        with TemporaryDirectory() as temp:
            win = Window(Path(temp))
            try:
                def legacy(ts, materials):
                    data = dict(
                        factory=None,
                        rule=asdict(Rule()),
                        layout="生产",
                        total=len(materials),
                        items=[asdict(item(str(i), m)) for i, m in enumerate(materials)],
                    )
                    win.store.db.execute(
                        "insert into history(ts,status,batch,details) values(?,?,?,?)",
                        (ts, "已核实", "", json.dumps(data, ensure_ascii=False, default=str)),
                    )
                    win.store.db.commit()

                yesterday = now.date() - timedelta(days=1)
                legacy(f"{yesterday} 09:00:00", ["双面格"])
                legacy(f"{yesterday} 09:10:00", [""])
                win.store.record(Rule(materials="双面格"), [item("A", "双面格")])
                win.store.record(
                    Rule(materials="吸水皮革,双面格"),
                    [item("B", "吸水皮革"), item("C", "双面格"), item("D", "吸水皮革")],
                )
                win.day.setCurrentIndex(0)
                win.history()
                rows = [
                    [win.ht.item(i, j).text() for j in range(win.ht.columnCount())]
                    for i in range(win.ht.rowCount())
                ]
                self.assertEqual(win.ht.columnCount(), 8)
                self.assertEqual(
                    [win.ht.horizontalHeaderItem(j).text() for j in range(8)],
                    ["编号", "时间", "状态", "批次号", "方案", "类别", "挂起原因", "张数"],
                )
                self.assertEqual(len(rows), len(win.records))
                self.assertEqual([r[4] for r in rows], ["生产"] * 4)
                self.assertEqual([r[5] for r in rows], ["吸水皮革、双面格", "双面格", "—", "双面格"])
                self.assertEqual([r[6] for r in rows], ["单件"] * 4)
                self.assertEqual([r[7] for r in rows], ["3", "1", "1", "1"])
                header = win.ht.horizontalHeader()
                self.assertEqual(header.sectionResizeMode(5), QHeaderView.Fixed)
                self.assertFalse(win.ht.wordWrap())
                self.assertEqual(header.defaultAlignment(), int(Qt.AlignCenter))
                self.assertEqual(
                    {win.ht.item(0, j).textAlignment() for j in range(8)},
                    {int(Qt.AlignCenter)},
                )
                win.resize(1170, 760)
                win.tabs.setCurrentIndex(
                    next(i for i in range(win.tabs.count()) if win.tabs.tabText(i) == "建批记录")
                )
                win.show()
                app.processEvents()
                widths = [win.ht.columnWidth(j) for j in range(win.ht.columnCount())]
                self.assertLessEqual(max(widths), 3 * min(widths))
                for width in (900, 1920):
                    win.resize(width, 760)
                    app.processEvents()
                    scaled = [win.ht.columnWidth(j) for j in range(win.ht.columnCount())]
                    self.assertEqual(sum(scaled), win.ht.viewport().width())
                    self.assertLessEqual(max(scaled), 3 * min(scaled))
                win.resize(1170, 760)
                app.processEvents()
                self.assertEqual(
                    sum(win.ht.columnWidth(j) for j in range(8)), win.ht.viewport().width()
                )
                self.assertGreaterEqual(win.ht.columnWidth(5), 200)
                self.assertGreater(win.ht.columnWidth(5), win.ht.columnWidth(6))
                self.assertGreater(win.ht.columnWidth(6), win.ht.columnWidth(4))
                self.assertEqual(
                    win.ht.weights, (45, 110, 50, 90, 55, 130, 90, 45)
                )
                self.assertEqual(
                    win.ht.minimums, (60, 172, 70, 88, 80, 90, 80, 58)
                )
                win.day.setCurrentIndex(win.day.findData(now.strftime("%Y-%m-%d")))
                win.history()
                self.assertEqual(win.ht.rowCount(), 2)
                self.assertEqual([win.ht.item(i, 5).text() for i in range(2)],
                                 ["吸水皮革、双面格", "双面格"])
            finally:
                win.close()
                win.store.db.close()

    def test_reason_column(self):
        from main import QApplication, Window

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp:
            win = Window(Path(temp))
            try:
                cases = [
                    ("成品", ["吸水皮革", "双面格"]),
                    ("成品 · 吸水皮革、双面格", ["吸水皮革", "双面格"]),
                    ("成品·吸水皮革、双面格", ["吸水皮革", "双面格"]),
                    ("单件", ["双面格"]),
                    ("多件", ["双面格"]),
                    ("单件和多件", ["双面格"]),
                    ("", ["双面格"]),
                ]
                for ts, (reason, materials) in enumerate(cases):
                    data = dict(
                        factory=None,
                        rule=asdict(Rule(reason=reason)),
                        layout="货架成品" if reason.startswith("成品") else "生产",
                        total=len(materials),
                        items=[asdict(item(str(i), m)) for i, m in enumerate(materials)],
                    )
                    win.store.db.execute(
                        "insert into history(ts,status,batch,details) values(?,?,?,?)",
                        (f"{datetime.now().date()} 09:0{ts}:00", "已核实", "",
                         json.dumps(data, ensure_ascii=False, default=str)),
                    )
                win.store.db.commit()
                win.day.setCurrentIndex(0)
                win.history()
                self.assertEqual(len(win.records), win.ht.rowCount())
                reasons = [win.ht.item(i, 6).text() for i in range(win.ht.rowCount())]
                self.assertEqual(
                    reasons,
                    ["—", "单件和多件", "多件", "单件", "成品", "成品", "成品"],
                )
                self.assertEqual(
                    [win.ht.item(i, 5).text() for i in range(win.ht.rowCount())],
                    ["双面格", "双面格", "双面格", "双面格", "吸水皮革、双面格",
                     "吸水皮革、双面格", "吸水皮革、双面格"],
                )
                self.assertEqual(
                    [win.ht.item(i, 4).text() for i in range(win.ht.rowCount())],
                    ["生产", "生产", "生产", "生产", "货架成品", "货架成品", "货架成品"],
                )
            finally:
                win.close()
                win.store.db.close()
