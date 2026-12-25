from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PySide6.QtCore import Qt
from main import QApplication, Window
from plan_dialog import PlanDialog
from ui_tables import column_widths


class TableLayout(TestCase):
    def test_minimums_and_rounding(self):
        self.assertEqual(column_widths(500, (1, 3), (160, 100)), [160, 340])
        self.assertEqual(column_widths(200, (1, 3), (160, 100)), [160, 100])
        self.assertEqual(sum(column_widths(1001, (40, 17, 17, 26), (200, 80, 80, 160))), 1001)

    def test_tables_follow_viewport(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            w.setAttribute(Qt.WA_DontShowOnScreen)
            d = PlanDialog(w, w.plan_view(), False)
            d.setAttribute(Qt.WA_DontShowOnScreen)
            try:
                w.show()
                w.set_result(0, None, "查询异常", "未响应")
                w.set_result(1, (0, 0), "无匹配订单", "")
                w.results.item(0, 0).setText("双面格、吸水皮革、镜面皮革卷材、" * 6)
                heights = []
                for t in (w.results, w.rt, w.ht, d.table):
                    if t is d.table:
                        d.show()
                    else:
                        w.tabs.setCurrentWidget(t.parentWidget())
                    for width in (1170, 1900):
                        t.window().resize(width, 940)
                        app.processEvents()
                        self.assertEqual(t.horizontalHeader().length(), t.viewport().width())
                        self.assertEqual(t.horizontalHeader().defaultAlignment(), Qt.AlignCenter)
                        for j in range(t.columnCount()):
                            if t.rowCount():
                                self.assertEqual(t.item(0, j).textAlignment(), Qt.AlignCenter)
                        if t is w.results:
                            self.assertLess(t.columnWidth(0), t.viewport().width() / 2)
                            heights.append(t.rowHeight(0))
                self.assertGreater(heights[0], heights[1])
                self.assertEqual(w.results.item(0, 3).toolTip(), "未响应")
                delegate = w.results.itemDelegateForColumn(1)
                self.assertEqual(delegate.displayText(w.results.item(0, 1).text(), w.locale()), "—")
                self.assertEqual(delegate.displayText(w.results.item(1, 1).text(), w.locale()), "0")
            finally:
                d.close()
                w.close()
                w.store.db.close()
