import json
from dataclasses import asdict
from datetime import datetime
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


class Records(TestCase):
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

                legacy("2020-01-01 09:00:00", ["双面格"])
                legacy("2020-01-01 09:10:00", [""])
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
                self.assertEqual(win.ht.horizontalHeaderItem(4).text(), "类别")
                self.assertEqual(win.ht.horizontalHeaderItem(5).text(), "挂起原因")
                self.assertEqual(len(rows), len(win.records))
                self.assertEqual([r[4] for r in rows], ["吸水皮革、双面格", "双面格", "—", "双面格"])
                self.assertEqual([r[6] for r in rows], ["3", "1", "1", "1"])
                self.assertEqual([r[7] for r in rows], ["生产"] * 4)
                header = win.ht.horizontalHeader()
                self.assertEqual(header.sectionResizeMode(4), QHeaderView.Fixed)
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
                self.assertGreaterEqual(win.ht.columnWidth(4), 200)
                win.day.setCurrentIndex(win.day.findData(now.strftime("%Y-%m-%d")))
                win.history()
                self.assertEqual(win.ht.rowCount(), 2)
                self.assertEqual([win.ht.item(i, 4).text() for i in range(2)],
                                 ["吸水皮革、双面格", "双面格"])
            finally:
                win.close()
                win.store.db.close()
