from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch
from connected import ConnectedERP
from engine import Item, Rule, Store
from worker import Worker, MorningEnded


def row(order, no=""):
    return ({"tid":order}, {}, {"batchNo":no}, 1)


class Submission(TestCase):
    def setUp(self):
        self.w = w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        self.now = datetime.now()
        self.batch = [Item(i,i,"单件","双面格","标准",1,self.now) for i in ("a","b")]
        self.rows = {i:row(i) for i in ("a","b")}
        self.complete = {i:row(i,"N1") for i in ("a","b")}
        w.erp = ConnectedERP(w.check,Mock(),Mock(),w.closing)
        w.erp.query = Mock(return_value=self.batch)
        self.events = []
        def call(op, **kwargs):
            self.events.append(op)
            return dict(ready=True,after="生产",clicked=True,released=True)
        w.erp.call = call
        self.decision = "submit"
        def ask(desc):
            self.events.append("ask")
            w.decision = self.decision
            w.reply.set()
        w.ask.connect(ask)

    def execute_batch(self, responses):
        with patch("api.fetch",side_effect=responses),patch("connected.time.sleep"):
            self.w.process_batches([(0,self.batch)],[Rule(node=True)],1,"fake",self.now,None,True)

    def test_last_window(self):
        from main import Window
        from daily_plan import defaults
        window, plan = Mock(), Mock()
        window.rules = [Rule()]
        plan.boot = (1,"fake","123")
        Window.run_task(window,defaults()[-1],plan)
        self.assertEqual(window.start.call_args.args[-1],"17:00")
        Window.run_task(window,defaults()[2],plan)
        self.assertEqual(window.start.call_args.args[-1],"")

    def test_changed_order_does_not_block_later_batch(self):
        a,b = self.batch
        c = Item("c","c","单件","双面格","标准",1,self.now)
        self.w.erp.query = Mock(side_effect=[[b],[b],[b],[c]])
        self.w.erp.submit = Mock(return_value="N")
        with patch("api.fetch",return_value=self.rows):
            self.w.process_batches([(0,[a,b]),(0,[c])],[Rule(node=True,minimum=1)],2,"fake",self.now,None,True)
        self.assertEqual(self.w.verified_codes,{"b","c"})
        self.assertEqual(self.w.held_orders,{"a"})
        self.assertEqual([x.args[0] for x in self.w.erp.submit.call_args_list],[[b],[c]])

    def test_full_batch_skipped_then_submit_unrelated_order(self):
        a,b = self.batch
        self.w.erp.query = Mock(side_effect=[[],[],[b]])
        self.w.erp.submit = Mock(return_value="N")
        with patch("api.fetch",return_value=self.rows):
            self.w.process_batches([(0,[a]),(0,[b])],[Rule(node=True,minimum=1)],2,"fake",self.now,None,True)
        self.assertEqual(self.w.verified_codes,{"b"})
        self.assertEqual(self.w.unread_batches,1)
        self.w.erp.submit.assert_called_once_with([b],"fake")

    def test_change_with_release_failure_stops(self):
        self.w.erp.release = Mock(side_effect=ValueError("未取消勾选"))
        with self.assertRaisesRegex(RuntimeError,"撤销失败"):
            self.execute_batch([self.rows,dict(self.rows,b=row("b","other"))])
        self.assertEqual(self.events,["prepare","ask"])

    def test_success(self):
        self.execute_batch([self.rows,self.rows,self.complete])
        self.assertEqual(self.events,["prepare","ask","submit"])
        self.assertEqual(self.w.verified_codes,{"a","b"})
        self.assertFalse(self.w.store.pending())

    def test_partial_pending(self):
        partial = {"a":row("a","N1")}
        with self.assertRaisesRegex(ValueError,"保留待核实"):
            self.execute_batch([self.rows,self.rows]+[partial]*5)
        self.assertEqual(self.events,["prepare","ask","submit"])
        self.assertTrue(self.w.store.pending())
        self.assertEqual(self.w.store.blocked(),{"a","b"})

    def test_sync(self):
        result = []
        self.w.sync_ready.connect(lambda ready,note:result.append(ready))
        for rows in [{"a":row("a","N1")},dict(self.complete,c=row("c","N1")),
                     dict(self.complete,b=row("c","N1")),dict(self.complete,b=row("b","N2")),
                     dict(self.complete,b=row("b")),self.complete]:
            with patch("api.fetch",return_value=rows):
                self.w.sync_batches([(1,"2026-12-26",[("a","a"),("b","b")])],"fake")
        self.assertEqual(result,[[],[],[],[],[],[(1,"N1")]])

    def test_skip(self):
        self.decision = "skip"
        self.execute_batch([self.rows])
        self.assertEqual(self.events,["prepare","ask","release"])
        self.assertEqual(self.w.skipped_batches,1)
        self.assertFalse(self.w.store.pending())

    def test_stop(self):
        self.decision = "stop"
        with self.assertRaises(InterruptedError):
            self.execute_batch([self.rows])
        self.assertEqual(self.events,["prepare","ask","release"])

    def test_change(self):
        self.execute_batch([self.rows,dict(self.rows,b=row("b","other"))])
        self.assertEqual(self.w.unread_batches,1)
        self.assertEqual(self.events,["prepare","ask","release"])
        self.assertFalse(self.w.store.pending())

    def test_expire(self):
        def expire(_):
            self.w.deadline = self.now - timedelta(seconds=1)
        self.w.ask.connect(expire)
        with self.assertRaises(MorningEnded):
            self.execute_batch([self.rows])
        self.assertEqual(self.events,["prepare","ask","release"])

    def test_stop_after_prepare(self):
        self.w.ask.connect(lambda _: self.w.stop.set())
        with self.assertRaises(InterruptedError):
            self.execute_batch([self.rows])
        self.assertEqual(self.events,["prepare","ask","release"])

    def test_record_failed(self):
        with patch.object(self.w.store,"record",side_effect=ValueError("db")),self.assertRaises(ValueError):
            self.execute_batch([self.rows,self.rows])
        self.assertEqual(self.events,["prepare","ask","release"])

    def test_confirmation_window(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from main import QApplication, Window, QTimer
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as root:
            w = Window(Path(root))
            w.browser = Mock()
            try:
                for label, expected in [("确认建批","submit"),("跳过本批","skip"),
                                        ("停止全部任务","stop"),("到期","stop")]:
                    seen = []
                    w.worker.reply.clear()
                    w.worker.confirm_until = datetime.now()+timedelta(seconds=-1 if label=="到期" else 3)
                    def visit():
                        dialog = app.activeModalWidget()
                        seen.append((dialog.defaultButton().text(), w.tabs.currentIndex()))
                        for button in dialog.buttons():
                            if button.text() == label:
                                button.click()
                                return
                    QTimer.singleShot(40,visit)
                    w.ask("单件 · 双面格 · 生产 2张\n已核对2条\n\nA / 1\nB / 2")
                    self.assertEqual(seen, [("停止全部任务", next(
                        i for i in range(w.tabs.count()) if w.tabs.tabText(i) == "方果 ERP"))])
                    self.assertEqual(w.worker.decision, expected)
                    self.assertTrue(w.worker.reply.is_set())
            finally:
                w.browser = None
                w.close()
                w.store.db.close()

    def test_stop_between_record_and_dispatch(self):
        record = self.w.store.record
        def stop(*args, **kw):
            job = record(*args, **kw)
            self.w.stop.set()
            return job
        with patch.object(self.w.store, "record", stop), self.assertRaises(InterruptedError):
            self.execute_batch([self.rows,self.rows])
        self.assertEqual(self.events,["prepare","ask","release"])
        self.assertFalse(self.w.store.pending())
        self.assertFalse(self.w.store.blocked())

    def test_lost_reply_keeps_lock(self):
        call = self.w.erp.call
        def lost(op, **options):
            if op == "submit":
                raise TimeoutError("unknown")
            return call(op, **options)
        self.w.erp.call = lost
        with self.assertRaises(TimeoutError):
            self.execute_batch([self.rows,self.rows])
        self.assertEqual(self.w.store.blocked(), {"a","b"})
        self.assertTrue(self.w.store.pending())
        self.assertNotIn("release",self.events)

    def test_scope_changed_before_query(self):
        from connected import ConnectionLost
        self.w.erp.login = Mock()
        for factory,dates in [("2",["a","b"]),("1",["a","c"])]:
            self.w.erp.scope = dict(factory=factory,dates=dates)
            with self.assertRaises(ConnectionLost):
                self.w.execute("run",[Rule()],1,"key",60,"1",expected_scope=("1",("a","b")))
        self.w.erp.query.assert_not_called()

    def test_browser_stop_before_commit(self):
        import time,queue
        from embedded import Browser, QUrl, URL
        browser = Mock(closed=False,loaded=True,seq=1,script="function check(){}")
        browser.url.return_value = QUrl(URL)
        browser.can_commit.return_value = False
        reply = queue.Queue()
        with patch("embedded.QTimer.singleShot") as timer:
            Browser.request(browser,(dict(op="submit",allowSubmit=True,expires=time.time()*1000+7000),reply))
            timer.call_args.args[1]()
            js = browser.page().runJavaScript
            js.call_args.args[-1]('{"awaitingCommit":true}')
            self.assertTrue(reply.get_nowait()["notClicked"])
            self.assertTrue(js.call_args.args[0].startswith("delete globalThis."))

    def test_commit_transport(self):
        import time, queue
        from embedded import Browser, QUrl, URL
        for reply, expected in [('{"clicked":true}', {"clicked": True}),
                                ('{"notClicked":true}', {"notClicked": True}),
                                ('', {"commitUnknown": True})]:
            browser = Mock(closed=False, loaded=True, seq=1, script="function check(){}")
            browser.url.return_value = QUrl(URL)
            browser.can_commit.return_value = True
            answer = queue.Queue()
            with patch("embedded.QTimer.singleShot") as timer:
                Browser.request(browser, (dict(op="submit", allowSubmit=True,
                                               expires=time.time()*1000+7000), answer))
                timer.call_args.args[1]()
                js = browser.page().runJavaScript
                js.call_args.args[-1]('{"awaitingCommit":true}')
                self.assertIn("JSON.stringify(", js.call_args.args[0])
                js.call_args.args[-1](reply)
                self.assertEqual(answer.get_nowait(), expected)

    def test_sync_external_never_releases_pending(self):
        db = self.w.store
        db.remember_query(self.now,"1",True,self.batch)
        db.record(Rule(),self.batch[1:],factory="1")
        self.assertEqual(db.sync_audited(self.now,"2",self.complete),0)
        self.assertEqual(db.sync_audited(self.now,"1",dict(self.complete,a=row("wrong","N1"))),1)
        self.assertEqual(db.sync_audited(self.now,"1",self.complete),2)
        self.assertEqual(db.sync_audited(self.now,"1",self.complete),2)
        result = db.overview(str(self.now.date()),False)
        self.assertCountEqual([r[1] for r in result],["ERP 已建批","待核实"])
        self.assertEqual(db.blocked(),{"b"})

    def test_simulation_factory_switch(self):
        w = self.w
        w.erp = Mock()
        w.erp.counts = (2,2)
        w.erp.query.return_value = self.batch
        for factory in ("A","B","A"):
            w.factory_id = factory
            w.execute("node",[Rule(node=True,minimum=1)],0,"",60)
        self.assertEqual(w.erp.prepare.call_count,2)
        self.assertEqual(w.erp.submit.call_count,0)

    def test_single_use_final_authorization(self):
        from pathlib import Path
        from playwright.sync_api import sync_playwright
        js = Path("factory.js").read_text(encoding="utf8").replace(
            "    const current=info();", "    return; const current=info();")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<div>全部结果(1条) 已选 1 条</div>
                <label>排版方案<input type="checkbox" checked></label><span class="el-select__wrapper">生产</span>
                <div class="order-review-table-wrap"><div class="vue-recycle-scroller" style="height:200px;overflow:auto">
                <div class="virtual-table-row-th"></div><div class="virtual-table-row-tr"></div></div></div>
                <button onclick="window.clicks++">审核并生成批次</button>
                <script>window.clicks=0;
                const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态'];
                document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
                document.querySelector('.virtual-table-row-tr').innerHTML=cols.map(c=>'<span>1</span>').join('')+'<input type="checkbox" checked>';
                </script>""")
            cmd = dict(op="submit",codes=["1"],layout="生产",allowSubmit=True,commitKey="testCommit")
            self.assertEqual(page.evaluate("("+js+")",cmd),{"awaitingCommit":True})
            self.assertEqual(page.evaluate("window.clicks"),0)
            self.assertEqual(page.evaluate("window.testCommit()"),{"clicked":True})
            self.assertEqual(page.evaluate("typeof window.testCommit"),"undefined")
            self.assertEqual(page.evaluate("("+js+")",cmd),{"awaitingCommit":True})
            page.evaluate("document.querySelector('button').disabled=true")
            self.assertTrue(page.evaluate("window.testCommit()")["notClicked"])
            self.assertEqual(page.evaluate("window.clicks"),1)
            page.evaluate("""() => {
                window.menuClicks=0;
                document.querySelector("button").outerHTML =
                  '<button aria-disabled="false"><span><div onclick="window.clicks++">审核并生成批次</div> | '+
                  '<div onclick="window.menuClicks++"><i></i></div></span></button>';
            }""")
            self.assertEqual(page.evaluate("("+js+")",cmd),{"awaitingCommit":True})
            self.assertEqual(page.evaluate("window.testCommit()"),{"clicked":True})
            self.assertEqual(page.evaluate("[clicks,menuClicks]"),[2,0])
            self.assertEqual(page.evaluate("("+js+")",cmd),{"awaitingCommit":True})
            page.evaluate("document.body.append(document.querySelector('button').cloneNode(true))")
            self.assertTrue(page.evaluate("window.testCommit()")["notClicked"])
            self.assertEqual(page.evaluate("[clicks,menuClicks]"),[2,0])
            browser.close()

    def test_sync_scope_and_program_source(self):
        from connected import ConnectionLost
        w=self.w
        w.factory_id="1"
        w.store.remember_query(self.now,"1",False,self.batch)
        scope=("1",("a","b"))
        info=({"factory":"1","dates":["a","b"]},None)
        w.erp.inspect=Mock(return_value=info)
        with patch("worker.api.fetch",return_value=self.complete):
            w.sync_audited(scope,"fake")
            w.erp.inspect.side_effect=[info,({"factory":"2","dates":["a","b"]},None)]
            with self.assertRaises(ConnectionLost):
                w.sync_audited(scope,"fake")
        day=str(self.now.date())
        self.assertEqual(len(w.store.overview(day,False)),2)
        self.execute_batch([self.rows,self.rows,self.complete])
        self.assertEqual([r[7] for r in w.store.overview(day,False)],["N1 · 程序建批"]*2)
