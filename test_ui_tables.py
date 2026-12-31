from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PySide6.QtCore import Qt
from main import QApplication, Window
from plan_dialog import PlanDialog
from ui_tables import column_widths


class TableLayout(TestCase):
    def test_switch_overview_reuses_rows_and_batches_layout(self):
        from datetime import date
        from unittest.mock import Mock

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            w.setAttribute(Qt.WA_DontShowOnScreen)
            try:
                table = w.overview.batch_table
                snapshot = dict(day=str(date.today()), factory="123", checked="09:30:00",
                                rows=[dict(no=f"Q{i}", time=f"08:07:{40-i:02}", category="双面格")
                                      for i in range(12)])
                w.store.put("latest_batch_list", snapshot)
                w.show()
                w.tabs.setCurrentWidget(w.overview)
                app.processEvents()
                changed = Mock()
                table.model().dataChanged.connect(changed)
                w.tabs.setCurrentIndex(0)
                w.tabs.setCurrentWidget(w.overview)
                app.processEvents()
                self.assertEqual(changed.call_count, 0)

                w.tabs.setCurrentIndex(0)
                snapshot["rows"][0]["category"] = "双面格、吸水皮革、" * 8
                w.store.put("latest_batch_list", snapshot)
                delegate = table.itemDelegate()
                measure = Mock(wraps=delegate.sizeHint)
                delegate.sizeHint = measure
                w.tabs.setCurrentWidget(w.overview)
                app.processEvents()
                self.assertEqual(table.item(0, 3).text(), snapshot["rows"][0]["category"])
                self.assertGreater(table.rowHeight(0), table.rowHeight(1))
                self.assertLess(measure.call_count, 10 * table.rowCount() * table.columnCount())
                narrow_height = table.rowHeight(0)
                w.resize(1900, 825)
                app.processEvents()
                self.assertLess(table.rowHeight(0), narrow_height)
            finally:
                w.close()
                w.store.db.close()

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
                self.assertEqual(w.results.item(0, 4).toolTip(), "未响应")
                delegate = w.results.itemDelegateForColumn(1)
                self.assertEqual(delegate.displayText(w.results.item(0, 1).text(), w.locale()), "—")
                self.assertEqual(delegate.displayText(w.results.item(1, 1).text(), w.locale()), "0")
            finally:
                d.close()
                w.close()
                w.store.db.close()

class OperatorFlow(TestCase):
    def test_real_modes_show_scope_and_cancel_before_start(self):
        from unittest.mock import Mock, patch

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            try:
                w.browser = Mock()
                w.worker.factory_id = "123"
                w.set_session("已登录")
                w.observed_scope = Mock(return_value=("123", ("2026-12-01", "2026-12-02")))
                w.keep_today.setChecked(False)
                with patch("main.confirm", return_value=False) as ask, patch.object(w, "start") as start:
                    for mode, action, effect in [(1, "逐批确认", "确认建批"), (2, "自动提交", "不再逐批确认")]:
                        w.mode.setCurrentIndex(mode)
                        for trigger in range(3):
                            w.trigger.setCurrentIndex(trigger)
                            self.assertEqual(w.plan_button.isHidden(), trigger != 2)
                            self.assertIn(action, w.execute_button.text())
                            if trigger == 2:
                                continue
                            w.execute_button.click()
                            info = ask.call_args.kwargs["info"]
                            for word in (effect, "123", "2026-12-01", "2026-12-02"):
                                self.assertIn(word, info)
                            self.assertIsNone(w.schedule)
                    self.assertEqual(ask.call_count, 4)
                    start.assert_not_called()
            finally:
                w.close()
                w.store.db.close()

    def test_page_reuses_matches_until_filter_changes(self):
        from overview import DayOverview, group_key
        from unittest.mock import patch

        app = QApplication.instance() or QApplication([])
        w = DayOverview(None)
        w.labels = ["全部"]
        w.rows = [("12", "已核实", f"O{i}", str(i), "纸", "", "1", "", "") for i in range(210)]
        w.group = group_key(w.rows[0])
        w.render()
        with patch("overview.group_key", side_effect=AssertionError):
            w.move_page(1)
        self.assertEqual(w.table.item(0, 0).text(), "O100")
        self.assertEqual(len(w.orders), 210)
        w.search.setText("O209")
        self.assertEqual(w.page, 0)
        self.assertEqual(w.orders, ["O209"])
        self.assertEqual(w.table.rowCount(), 1)

    def test_header_login_and_task_states(self):
        from datetime import datetime
        from unittest.mock import patch
        from PySide6.QtWidgets import QPushButton

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            try:
                self.assertTrue(w.state.isHidden())
                self.assertNotIn("打开方果", [b.text() for b in w.findChildren(QPushButton)])
                for raw, shown in [("待登录", "请登录方果"), ("网页待确认", "网页待确认"),
                                   ("已连接 · 已登录", "已登录")]:
                    w.set_session(raw)
                    self.assertEqual(w.webstate.text(), shown)
                with patch.object(w.worker.queue, "put"):
                    w.start("test")
                    self.assertEqual(w.state.text(), "正在只读测试")
                    w.worker.check_state.emit("工厂端缺码，暂缓 2 张")
                    self.assertIn("暂缓 2 张", w.summary.text())
                    w.done(True)
                    self.assertTrue(w.state.isHidden())
                    w.mode.setCurrentIndex(1)
                    w.start("run")
                    self.assertEqual(w.state.text(), "正在建批")
                    w.pause()
                    self.assertEqual(w.state.text(), "正在暂停")
                    w.worker.paused_at_checkpoint.emit()
                    self.assertEqual(w.state.text(), "已暂停")
                    w.pause()
                    self.assertEqual(w.state.text(), "正在建批")
                    w.done(False)
                    self.assertIn("查看原因", w.state.text())
                    w.state.linkActivated.emit("log")
                    self.assertIs(w.tabs.currentWidget(), w.pages["详细日志"])
                    w.schedule = 1
                    w.next = datetime(2026, 12, 31, 14, 30)
                    w.show_activity()
                    self.assertIn("14:30", w.state.text())
                    w.pause()
                    self.assertEqual(w.state.text(), "已暂停")
                    w.pause()
                    self.assertIn("14:30", w.state.text())
                    w.stop()
                    self.assertTrue(w.state.isHidden())
            finally:
                w.busy = False
                w.close()
                w.store.db.close()

    def test_header_daily_waiting(self):
        from datetime import datetime
        from unittest.mock import patch
        from daily_plan import task, DailyPlan

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            try:
                with patch("main.datetime") as clock:
                    clock.now.return_value = datetime(2026, 12, 31, 13, 30)
                    w.trigger.setCurrentIndex(2)
                    w.daily = DailyPlan(w.store, [task("下午", "14:30", 0)], (1, "123"))
                    w.schedule = 2
                    w.tick()
                    self.assertEqual(w.state.text(), "等待执行 · 下次 14:30")
                    w.pause()
                    w.set_session("已登录")
                    self.assertEqual(w.state.text(), "已暂停")
                    w.pause()
                    self.assertIn("14:30", w.state.text())
            finally:
                w.close()
                w.store.db.close()
