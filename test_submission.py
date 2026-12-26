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
        with self.assertRaisesRegex(ValueError,"确认期间"):
            self.execute_batch([self.rows,dict(self.rows,b=row("b","other"))])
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
                    self.assertEqual(seen, [("停止全部任务", w.factory_tab)])
                    self.assertEqual(w.worker.decision, expected)
                    self.assertTrue(w.worker.reply.is_set())
            finally:
                w.browser = None
                w.close()
                w.store.db.close()
