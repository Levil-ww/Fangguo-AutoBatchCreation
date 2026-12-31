from dataclasses import replace
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from daily_plan import DailyPlan, defaults
from engine import Item, Rule, Store
from worker import Worker


class DailyChecks(TestCase):
    def setUp(self):
        self.db = Store(":memory:")
        self.addCleanup(self.db.db.close)
        self.now = datetime.now().replace(hour=16, minute=0, second=0)
        self.day = str(self.now.date())
        self.a = Item("A","1","多件","双面格","标准",1,self.now)
        self.b = replace(self.a, code="2", material="吸水皮革")
        self.c = replace(self.b, code="3", order="C")
        self.w = Worker(None)
        self.w.store = self.db
        self.w.factory_id = "123"

    def test_window_expires_in_queue(self):
        last = defaults()[-1]
        for minute in [10, 11, 25]:
            p = DailyPlan(self.db,[last],(1,str(minute)))
            p.collect(self.now)
            result = p.take(self.now.replace(minute=minute))
            if minute == 10:
                self.assertEqual(result,last)
            else:
                self.assertIsNone(result)
                self.assertIn("已跳过",p.records["last"])

    def test_point_blocked_by_earlier_task(self):
        pu = defaults()[1]
        p = DailyPlan(self.db,[pu],(1,"123"))
        p.collect(self.now.replace(hour=9))
        self.assertIsNone(p.take(self.now.replace(hour=9,minute=1)))

    def run_skip(self, minimum, after):
        rules = [Rule(reason="多件",materials=m,node=True,minimum=minimum)
                 for m in ("双面格","吸水皮革")]
        self.w.process_one = Mock(side_effect=[False,None])
        self.w.process_batches([(0,[self.a])],rules,1,self.now,None,True)
        self.w.process_batches([(1,after)],rules,1,self.now,None,True)

    def test_skip_also_blocks_next_phase(self):
        self.run_skip(1,[self.b])
        self.assertEqual(self.w.process_one.call_count,1)
        self.assertEqual(self.w.held_orders,{"A"})

    def test_skip_preserves_unrelated_order(self):
        self.run_skip(1,[self.b,self.c])
        self.assertEqual(self.w.process_one.call_args.args[1],[self.c])
        self.assertEqual(self.w.held_orders,{"A"})

    def test_skip_respects_minimum(self):
        self.run_skip(2,[self.b,self.c])
        self.assertEqual(self.w.process_one.call_count,1)
        self.assertEqual(self.w.held_orders,{"A","C"})

    def test_overview_isolated_and_deduplicated(self):
        self.db.remember_query(self.now,"123",False,[self.a,self.b,replace(self.c,ok=False)])
        self.db.remember_query(self.now,"123",False,[self.b])
        self.db.remember_query(self.now,"456",False,[self.b])
        self.db.remember_query(self.now,"123",True,[self.a])
        for _ in range(2):
            self.db.record(Rule(),[self.a],"模拟","123")
        self.db.record(Rule(),[self.c],"演示")
        job = self.db.record(Rule(),[self.a],factory="123")
        self.assertCountEqual([r[1] for r in self.db.overview(self.day,False)],
                              ["待核实","未入批","未入批","异常或暂缓"])
        self.db.finish(job,"N7")
        self.assertCountEqual([r[1] for r in self.db.overview(self.day,False)],
                              ["已核实","未入批","未入批","异常或暂缓"])
        self.assertEqual([r[1] for r in self.db.overview(self.day,True)],["已模拟"])
        self.assertFalse(self.db.overview("2020-01-01",False))

    def test_batch_sync_runs_without_opening_overview(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from main import Window, QApplication
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                w.browser = Mock()
                w.worker.factory_id = "123"
                sync = w.browser.factory_views.sync_batches
                home = w.tabs.currentWidget()
                self.assertIsNot(home, w.overview)
                self.assertTrue(w.timer.isActive())
                w.webstate.setText("待登录")
                w.timer.timeout.emit()
                sync.assert_not_called()
                w.webstate.setText("已登录")
                w.timer.timeout.emit()
                w.timer.timeout.emit()
                sync.assert_called_once()
                sync.call_args.args[2](dict(factory="123", rows=[dict(no="Q1", time="08:00:00")]))
                self.assertEqual(w.overview.orders, ["Q1"])
                self.assertIs(w.tabs.currentWidget(), home)
                w.tabs.setCurrentWidget(w.overview)
                w.overview.mode.setCurrentIndex(0)
                w.tabs.setCurrentWidget(home)
                w.timer.timeout.emit()
                sync.assert_called_once()
                w.batch_last -= timedelta(minutes=10)
                w.timer.timeout.emit()
                self.assertEqual(sync.call_count, 2)
                sync.call_args.args[2](dict(factory="123", rows=[dict(no="Q2", time="08:10:00")]))
                self.assertEqual(w.store.batch_overview(self.day)[1][0][2], "Q2")
                self.assertEqual(w.overview.mode.currentIndex(), 0)
                self.assertIs(w.tabs.currentWidget(), home)
            finally:
                w.close()
                w.store.db.close()

    def test_auto_batch_sync_preserves_review_and_snapshot(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from main import Window, QApplication
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                w.browser = Mock()
                w.worker.factory_id = "123"
                w.webstate.setText("已连接 · 已登录")
                sync = w.browser.factory_views.sync_batches
                w.tabs.setCurrentWidget(w.overview)
                sync.assert_called_once()
                self.assertFalse(w.busy)
                self.assertFalse(w.browser.setUrl.called)
                sync.call_args.args[2](dict(factory="123", rows=[dict(no="Q1",time="08:07:40",qty=85)]))
                with patch("main.datetime", wraps=datetime) as clock:
                    w.batch_last = self.now
                    clock.now.return_value = self.now + timedelta(minutes=9)
                    w.sync_batch_list()
                    sync.assert_called_once()
                    clock.now.return_value = self.now + timedelta(minutes=10)
                    w.sync_batch_list()
                    self.assertEqual(sync.call_count, 2)
                    sync.call_args.args[2](dict(factory="123", rows=[
                        dict(no="Q1",time="08:07:40",mapped=36,total=39,printed=36),
                        dict(no="Q2",time="08:08:00",mapped=72,total=72)]))
                    self.assertCountEqual(w.overview.orders, ["Q1", "Q2"])
                    index = w.overview.orders.index("Q1")
                    self.assertEqual(w.overview.batch_table.item(index,5).text(), "36/39")
                    self.assertEqual(w.overview.batch_table.item(index,7).text(), "已印刷，跳过")
                    clock.now.return_value = self.now + timedelta(minutes=19, seconds=59)
                    w.sync_batch_list()
                    self.assertEqual(sync.call_count, 2)
                    clock.now.return_value = self.now + timedelta(minutes=20)
                    w.sync_batch_list()
                    self.assertEqual(sync.call_count, 3)
                sync.call_args.args[2](dict(factory="123", rows=[
                    dict(no="Q1",time="08:07:40",scheme="生产",mapped=39,total=39,printed=0)]))
                self.assertEqual(w.overview.batch_table.item(0,7).text(), "已印刷，跳过")
                w.overview.search.setText("Q1")
                w.overview.batch_sync.click()
                sync.call_args.args[2](dict(error="未读全批次"))
                self.assertFalse(w.pulls.ready)
                self.assertIn("同步失败",w.overview.hint.text())
                self.assertEqual(w.overview.orders,["Q1"])
                self.assertEqual(w.overview.search.text(),"Q1")
                w.overview.batch_sync.click()
                sync.call_args.args[2](dict(factory="456",rows=[]))
                self.assertEqual(w.store.batch_overview(self.day)[1][0][2],"Q1")
            finally:
                w.close()
                w.store.db.close()

    def test_batch_changes_retry_before_reporting_failure(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from main import Window, QApplication
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                w.browser = Mock()
                w.worker.factory_id = "123"
                w.webstate.setText("已登录")
                sync = w.browser.factory_views.sync_batches
                conflict = dict(error="批次内容变化 · Q1 套图 1→2", batchChanged=True)
                with patch("main.QTimer.singleShot") as timer:
                    w.sync_batch_list()
                    sync.call_args.args[2](conflict)
                    self.assertTrue(w.batch_running)
                    self.assertNotIn("失败", w.overview.batch_notice)
                    w.sync_batch_list()
                    sync.assert_called_once()
                    timer.call_args.args[-1]()
                    self.assertEqual(sync.call_count, 2)
                    sync.call_args.args[2](dict(factory="123", rows=[dict(no="Q1",time="08:00:00")]))
                    self.assertFalse(w.batch_running)
                    saved = w.store.get("latest_batch_list", {})
                    self.assertEqual(saved["rows"][0]["no"], "Q1")
                    w.sync_batch_list(True)
                    for _ in range(2):
                        sync.call_args.args[2](conflict)
                        timer.call_args.args[-1]()
                    timer.reset_mock()
                    sync.call_args.args[2](conflict)
                    timer.assert_not_called()
                    self.assertIn("同步失败", w.overview.batch_notice)
                    self.assertFalse(w.pulls.ready)
                    self.assertEqual(w.store.get("latest_batch_list", {}), saved)
                    w.sync_batch_list(True)
                    sync.call_args.args[2](conflict)
                    w.worker.factory_id = "456"
                    timer.call_args.args[-1]()
                    self.assertFalse(w.batch_running)
                    self.assertEqual(sync.call_count, 6)
            finally:
                w.close()
                w.store.db.close()

    def test_auto_pull_refreshes_after_one_minute_and_rechecks_next_batch(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from main import Window, QApplication
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            w = Window(Path(folder))
            try:
                w.browser = Mock()
                w.webstate.setText("已登录")
                q = w.pulls
                q.enabled = True
                q.factory = w.worker.factory_id = w.overview.factory = "123"
                q.day, q.records, q.target = self.day, {}, []
                q.key = f"pull:{q.day}:{q.factory}"
                q.run = Mock()
                sync = w.browser.factory_views.sync_batches
                with patch("main.datetime", wraps=datetime) as clock:
                    clock.now.return_value = self.now
                    w.batch_last = self.now - timedelta(seconds=59)
                    w.sync_batch_list()
                    sync.assert_not_called()
                    w.batch_last -= timedelta(seconds=1)
                    w.sync_batch_list()
                    sync.assert_called_once()
                row = dict(no="26123118", time="10:31:06", scheme="生产", mapped=49, total=49, printed=0)
                first = dict(row, no="26123117", time="10:13:39")
                sync.call_args.args[2](dict(factory="123", rows=[first, row]))
                q.advance()
                self.assertEqual(q.row["no"], first["no"])
                q.prepare((None, 100))
                q.progress((49, True))
                q.run.reset_mock()
                q.advance()
                self.assertEqual(sync.call_count, 2)
                q.run.assert_not_called()
                sync.call_args.args[2](dict(factory="123", rows=[dict(row, total=48, mapped=47, printed=47)]))
                q.advance()
                q.run.assert_not_called()
                self.assertEqual(w.store.get("latest_batch_list", {})["rows"][0]["total"], 48)
            finally:
                w.pulls.timer.stop()
                w.close()
                w.store.db.close()

    def test_local_verified_batch_before_snapshot(self):
        from overview import DayOverview
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        view = DayOverview(self.db)
        self.addCleanup(view.close)
        view.factory = "123"
        view.mode.setCurrentIndex(2)
        self.db.record(Rule(),[self.c],"模拟","123")
        self.db.finish(self.db.record(Rule(),[self.a],factory="456"),"Q2","程序建批")
        job = self.db.record(Rule(),[self.b],factory="123")
        view.check_refresh()
        self.assertFalse(view.orders)
        self.db.finish(job,"Q1","程序建批")
        view.check_refresh()
        self.assertEqual(view.orders,["Q1"])
        self.assertEqual(view.batch_table.item(0,5).text(),"待同步")
        self.db.put("latest_batch_list",dict(factory="123",day=self.day,checked="10:00:00",
                    rows=[dict(no="Q1",time="09:59:59",mapped=36,total=55)]))
        view.check_refresh()
        self.assertEqual(view.batch_table.rowCount(),1)
        self.assertEqual(view.batch_table.item(0,5).text(),"36/55")
        self.assertEqual(view.batch_table.item(0,6).text(),"本机自动建批")

    def test_dissolved_batches_leave_overview_but_keep_history(self):
        from PySide6.QtWidgets import QApplication
        from overview import DayOverview
        app = QApplication.instance() or QApplication([])
        for item, no in [(self.a, "26122930"), (self.b, "26122931")]:
            self.db.finish(self.db.record(Rule(), [item], factory="123"), no, "程序建批")
        view = DayOverview(self.db)
        self.addCleanup(view.close)
        view.factory = "123"
        view.mode.setCurrentIndex(2)
        self.assertEqual(set(view.orders), {"26122930", "26122931"})
        snapshot = dict(day=self.day, factory="123", checked="23:59:59",
                        rows=[dict(no="26122929", time="11:36:03", mapped=5,total=5),
                              dict(no="26122932", time="13:14:47", mapped=36,total=41)])
        self.db.put("latest_batch_list", snapshot)
        view.reload()
        self.assertEqual(view.orders, ["26122932", "26122929"])
        self.assertIn("2 批 · 套图 41/46", view.metrics.button(0).text())
        self.assertIn("0 批", view.metrics.button(1).text())
        self.assertNotIn("待 ERP 同步", view.hint.text())
        self.assertEqual({r[3] for r in self.db.history(self.day)}, {"26122930", "26122931"})
        self.db.put("latest_batch_list", dict(snapshot, rows=[]))
        view.reload()
        self.assertEqual(view.orders, [])

    def test_batch_verified_during_sync_waits_for_next_snapshot(self):
        job = self.db.record(Rule(), [self.a], factory="123")
        started = datetime.now().isoformat(" ", timespec="microseconds")
        self.db.finish(job, "Q1", "程序建批")
        snapshot = dict(day=self.day, factory="123", checked="23:59:59", started=started, rows=[])
        self.db.put("latest_batch_list", snapshot)
        self.assertEqual(self.db.batch_overview(self.day)[1][0][2:4], ("Q1", None))
        self.db.put("latest_batch_list", dict(snapshot, started=self.day + " 23:59:59.999999"))
        self.assertEqual(self.db.batch_overview(self.day)[1], [])

    def test_batch_snapshot(self):
        from PySide6.QtWidgets import QApplication
        from overview import DayOverview
        app = QApplication.instance() or QApplication([])
        self.db.finish(self.db.record(Rule(), [self.a], factory="123"), "Q1", "程序建批")
        self.db.finish(self.db.record(Rule(), [self.b], factory="456"), "Q2", "程序建批")
        self.db.record(Rule(), [self.c], factory="123")
        self.db.put("latest_batch_list", dict(day=self.day, factory="123", checked="09:30:00",
                    rows=[dict(no="Q1", time="08:07:40", mapped=85,total=85, printed=1, scheme="UV:生产",
                               category="防辣椒油、双面格", kind="单"), dict(no="Q2", time="08:07:36", qty=90)]))
        view = DayOverview(self.db)
        self.addCleanup(view.close)
        view.mode.setCurrentIndex(2)
        self.assertIn("2 批 · 套图 85/85 · 1 批待同步", view.metrics.button(0).text())
        self.assertEqual([view.batch_table.item(0, j).text() for j in range(7)],
                         ["08:07:40", "Q1", "UV:生产", "防辣椒油、双面格", "单件", "85/85", "本机自动建批"])
        self.assertEqual(view.batch_table.item(0, 7).text(), "已印刷，跳过")
        self.assertEqual(view.batch_table.item(1, 5).text(), "待同步")
        self.assertIn("旧快照", view.hint.text())
        for term in ("双面格", "单件", "UV:生产"):
            view.search.setText(term)
            self.assertEqual(view.orders, ["Q1"])
        view.search.clear()
        view.metrics.button(1).click()
        self.assertEqual(view.orders, ["Q1"])
        view.metrics.button(2).click()
        self.assertEqual(view.orders, ["Q2"])
        self.assertIn("3", self.db.blocked())
        self.assertEqual(self.db.batch_overview("2020-01-01"), (None, []))
        view.search.setText("Q2")
        view.mode.setCurrentIndex(0)
        self.assertEqual(view.summary.rowCount(), 3)

    def test_batch_pages(self):
        from pathlib import Path
        from playwright.sync_api import sync_playwright
        source = "(" + Path("factory.js").read_text(encoding="utf8") + ")"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            source = source.replace('location.origin!=="https://fangguo.com" || !location.pathname.startsWith("/factory/")', 'false')
            page.set_content("""
              方果(10732) 按批次展示 按日期展示 全部结果(2条)
              <button>搜索</button>
              <div class="el-date-editor"><input value="2026-12-28 00:00:00"><input value="2026-12-28 23:59:59"></div>
              <table><thead><tr><th>序号</th><th>合批次时间</th><th>类别</th><th>批次号</th><th>打印面单</th><th>套图</th>
              <th>印刷</th><th>单多件</th><th>审核方案</th></tr></thead>
              <tbody><tr><td>1</td><td>2026-12-28 08:07:40</td>
              <td><span class="el-tag">防辣椒油</span><span class="el-tag">双面格</span></td>
              <td id="no">26122804<br>Q</td><td>99/99</td><td>74/85</td><td>68/85</td><td>单</td><td>UV:生产</td></tr></tbody></table>
              <div class="el-pagination"><div class="el-pager"><span id="pg" class="is-active">1</span></div>
              <button class="btn-next" onclick="pg.textContent='2';no.textContent='26122803Q'">下一页</button></div>""")
            args = dict(op="batchList", day="2026-12-28", expires=4102444800000)
            data = page.evaluate(source, args)
            self.assertEqual(data.get("factory"), "10732", data)
            self.assertEqual([(r["no"], r["total"]) for r in data["rows"]], [("26122804Q",85), ("26122803Q",85)])
            for r in data["rows"]:
                self.assertEqual((r["scheme"], r["category"], r["kind"]),
                                 ("UV:生产", "防辣椒油、双面格", "单"))
                self.assertEqual(r["mapped"],74)
                self.assertEqual(r["printed"],68)
            self.assertIn("第一页", page.evaluate(source, args)["error"])
            self.assertIn("今天全天", page.evaluate(source, dict(args, day="2026-12-29"))["error"])
            page.evaluate("pg.textContent='1'")
            page.evaluate("""()=>{
                const row=document.querySelector('tbody tr').cloneNode(true);
                row.cells[5].textContent='75/85';
                document.querySelector('tbody').append(row);
            }""")
            conflict = page.evaluate(source, args)
            self.assertTrue(conflict["batchChanged"])
            self.assertIn("26122803Q", conflict["error"])
            self.assertIn("套图 74→75", conflict["error"])
            page.evaluate("document.querySelector('tbody tr:last-child').remove()")
            page.get_by_text("68/85", exact=True).evaluate("cell=>cell.textContent='--'")
            self.assertIn("印刷数量异常", page.evaluate(source, args)["error"])
            page.get_by_text("印刷", exact=True).evaluate("cell=>cell.textContent='其他'")
            self.assertIn("请显示列：印刷", page.evaluate(source, args)["error"])
            browser.close()

    def test_batch_auto_today(self):
        from pathlib import Path
        from playwright.sync_api import sync_playwright
        source = "(" + Path("factory.js").read_text(encoding="utf8") + ")"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.route("**/*",lambda route:route.fulfill(content_type="text/html; charset=utf-8",body="""
              方果(10732) <button onclick="panel.hidden=false">批次管理</button>
              <section id="panel" hidden>按日期展示 <button>按批次展示</button>
              <button onclick="window.allPrint=true">全部</button>
              <div class="el-date-editor"><input id="start" value="2026-12-22 00:00:00">
              <input value="2026-12-28 23:59:59"></div>
              <button class="el-picker-panel__shortcut" onclick="start.value='2026-12-28 00:00:00'">今天</button>
              <button onclick="this.className='el-button is-loading';setTimeout(()=>{this.className='';result.hidden=false},100)">搜索</button>
              <div hidden id="result">全部结果(1条)
              <table><thead><tr><th>序号</th><th>合批次时间</th><th>批次号</th><th>打印面单</th><th>套图</th><th>印刷</th></tr></thead>
              <tbody><tr><td>1</td><td>2026-12-28 08:07:40</td><td>Q1</td><td>3/3</td><td>0/85</td><td>0/85</td></tr></tbody></table>
              </div></section>"""))
            page.goto("https://fangguo.com/factory/usual/orderReview")
            args = dict(op="batchList", auto=True, factory="10732",day="2026-12-28", expires=4102444800000)
            data = page.evaluate(source,args)
            self.assertIn("rows",data)
            self.assertEqual(data["rows"][0]["total"],85)
            self.assertEqual(data["rows"][0]["printed"],0)
            self.assertTrue(page.evaluate("window.allPrint"))
            self.assertIn("工厂不一致",page.evaluate(source,dict(args,factory="999"))["error"])
            browser.close()

    def test_overview_controls(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import Qt
        from overview import DayOverview
        app = QApplication.instance() or QApplication([])
        self.db.remember_query(self.now,"123",False,[self.a,self.b])
        self.db.record(Rule(),[self.c],factory="123")
        view = DayOverview(self.db)
        view.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(view.close)
        view.show()
        app.processEvents()
        self.assertEqual(view.summary.rowCount(),3)
        view.metrics.button(2).click()
        self.assertEqual(view.summary.rowCount(),2)
        self.assertEqual(view.orders,["A"])
        view.search.setText("吸水")
        self.assertEqual(view.summary.rowCount(),1)
        view.mode.setCurrentIndex(1)
        self.assertEqual(view.summary.rowCount(),0)
        self.assertTrue(view.metrics.button(4).isHidden())
        self.db.record(Rule(),[self.c],"模拟","123")
        view.check_refresh()
        self.assertEqual(view.orders,["C"])

    def test_product_code_from_review_columns(self):
        from order_rows import parse
        from overview import DayOverview
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        expected = ["双面格-标准-30x100-绿芜花事;30x100",
                    "双面格-定制-定制尺寸-晚樱;21.5x96CM",
                    "双面格-定制-裁剪有图-塞纳时光;80x140CM裁剪有图李艳玲"]
        rows = []
        for i, code in enumerate(expected):
            material, color, model, design = code.split("-", 3)
            rows.append(dict(订单号=str(i), 条码=str(i), 材质=material, 颜色=color, 型号=model,
                             图号=design, 审核状态="未审核", 单多="单件", 推送时间=self.day+" 12:00:00"))
        rows.extend([dict(rows[0], 条码="3", 图号="-"), dict(rows[0], 条码="4", 商品编码="ERP-原码")])
        items = parse(rows, "单件")
        self.assertEqual([x.product_code for x in items], expected + ["", "ERP-原码"])
        self.db.remember_query(self.now, "123", False, items)
        view = DayOverview(self.db)
        self.addCleanup(view.close)
        view.reload()
        view.open_group(0)
        for code in expected:
            view.search.setText(code.split(";")[0])
            self.assertEqual(view.table.rowCount(), 1)
            self.assertEqual(view.table.item(0, 2).text(), code)

    def test_large_group_and_product_search(self):
        from PySide6.QtWidgets import QApplication
        from overview import DayOverview
        from order_rows import parse
        app = QApplication.instance() or QApplication([])
        item, = parse([dict(订单号="A", 条码="1", 商品编码="双面格-标准-30x80-花",
                           材质="双面格", 颜色="标准", 单多="单件",
                           审核状态="未审核", 推送时间=self.now.strftime("%Y-%m-%d %H:%M:%S"))], "单件")
        self.db.remember_query(self.now, "123", False, (
            replace(item, code=str(i), order=str(i // 2)) for i in range(4202)))
        view = DayOverview(self.db)
        self.addCleanup(view.close)
        view.reload()
        self.assertEqual(view.summary.rowCount(), 1)
        self.assertEqual(view.summary.item(0, 2).text(), "2,101")
        self.assertEqual(view.summary.item(0, 3).text(), "4,202")
        view.search.setText("标准-30")
        view.summary.cellClicked.emit(0, 6)
        self.assertEqual(view.table.rowCount(), 100)
        self.assertEqual(view.table.item(0, 2).text(), "双面格-标准-30x80-花")
        self.assertEqual(view.table.item(0, 3).text(), "单件")
        view.next_page.click()
        self.assertEqual(view.page, 1)
        self.assertEqual(len(view.orders), 2101)
        view.search.setText("30x80")
        self.assertEqual(view.page, 0)
        view.back.click()
        self.assertEqual(view.summary.rowCount(), 1)
        self.db.finish(self.db.record(Rule(), [item], factory="456"), "B1", "程序建批")
        view.reload()
        view.metrics.button(1).click()
        view.summary.cellClicked.emit(0, 6)
        self.assertEqual([view.table.item(0, i).text() for i in range(4)],
                         ["A", "1", "双面格-标准-30x80-花", "单件"])
