from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch

from connected import ConnectedERP
from engine import Rule, Store
from factory_lookup import check_orders, lookup, read_orders
from worker import Worker


def trade(**kwargs):
    line = dict(tid="child", barcode="C", num=1, shipStatus=False, batchNo="",
                cancelStatus=False, refundStatus=0, lockStatus=False)
    line.update(kwargs)
    return dict(tid="T", num=line["num"], cancelStatus=False, tradeOrderItems=[line])


class FactoryFlow(TestCase):
    def setUp(self):
        self.w = w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = ConnectedERP(w.check, Mock(), Mock(), w.closing)
        w.erp.call = self.call
        self.events = []
        self.change = {}
        self.detail = [dict(barCode="C", tid="T", batchNo="N")]
        self.decision = "submit"
        self.now = datetime.now()
        def ask(_):
            self.events.append("ask")
            w.decision = self.decision
            w.reply.set()
        w.ask.connect(ask)

    def call(self, op, **kw):
        self.events.append(kw.get("kind", op))
        day = self.now.date()
        if op == "status":
            return dict(factory="10732", dates=[f"{day} 00:00:00",f"{day} 23:59:59"])
        if op == "query":
            return dict(rows=[dict(单多="单件", 条码="C", 订单号="T", 总件数="1", 材质="双面格",
                                  颜色="标准", 推送时间=f"{day} 09:00:00", 挂起状态="单件", 审核状态="未审核")])
        if op == "factoryLookup":
            if kw["kind"] == "orders":
                self.assertEqual(kw["values"], ["T"])
                return dict(rows=[trade(**(self.change if "prepare" in self.events else {}))])
            if kw["kind"] == "ready":
                return dict(rows=[])
            if kw["kind"] == "code":
                self.assertEqual(kw["values"], ["C"])
                return dict(rows=self.detail[:1])
            if kw["kind"] == "batch":
                self.assertEqual(kw["values"], ["N"])
                return dict(rows=self.detail)
        if op in ("prepare", "submit", "release"):
            self.assertEqual(kw["codes"], ["C"])
            return dict(ready=True, after="生产", clicked=True, released=True)
        self.fail(op)

    def execute(self, mode=1):
        with patch("api.fetch", side_effect=AssertionError("unexpected API")), patch("connected.time.sleep"):
            self.w.execute("run", [Rule(node=True, minimum=1)], mode, "", 60, "10732")

    def test_semi(self):
        self.execute()
        self.assertEqual([x for x in self.events if x not in ("status","query")],
                         ["orders","ready","orders","prepare","ask","orders","submit","code","batch"])
        self.assertEqual(self.w.verified_codes, {"C"})

    def add_missing_order(self, *, during_prepare=False, recover=False):
        def call(op, **kw):
            if kw.get("kind") == "orders" and "U" in kw["values"]:
                ids = kw["values"]
                rows = [trade()] if "T" in ids else []
                if ids == ["U"]:
                    self.events.append("retry U")
                if (during_prepare and "ready" not in self.events) or (recover and ids == ["U"]):
                    rows.append(dict(trade(barcode="D"), tid="U"))
                return dict(rows=rows)
            result = self.call(op, **kw)
            if op == "query":
                result["rows"].append(dict(result["rows"][0], 订单号="U", 条码="D"))
            return result
        self.w.erp.call = call

    def test_missing_in_plan(self):
        self.add_missing_order()
        self.execute()
        self.assertIn("retry U", self.events)
        self.assertEqual(self.w.verified_codes, {"C"})
        note, = self.w.store.db.execute("select note from daily_seen where code='D'").fetchone()
        self.assertIn("缺少", note)

    def test_merged_single_through_confirmation_and_verification(self):
        merged = "123&456"
        self.detail[0]["tid"] = "456"
        def call(op, **kw):
            if kw.get("kind") == "orders":
                if kw["values"] == [merged]:
                    return dict(rows=[])
                self.assertEqual(kw["values"], ["123", "456"])
                return dict(rows=[dict(trade(), tid="456")])
            result = self.call(op, **kw)
            if op == "query":
                result["rows"][0]["订单号"] = merged
            return result
        self.w.erp.call = call
        self.execute()
        self.assertEqual(self.w.verified_codes, {"C"})
        self.assertEqual(self.events.count("submit"), 1)
        self.assertEqual(self.w.store.db.execute("select order_no from daily_seen").fetchone()[0], merged)

    def test_missing_during_prepare(self):
        self.add_missing_order(during_prepare=True)
        self.execute()
        self.assertIn("U", self.w.held_orders)
        self.assertEqual(self.events.count("ask"), 1)
        self.assertEqual(self.w.verified_codes, {"C"})

    def test_retry_recovers(self):
        self.add_missing_order(recover=True)
        states = []
        self.w.api_state.connect(states.append)
        self.w.execute("test", [Rule(node=True)], 1, "", 60)
        self.assertIn("工厂端已核对 2 码", states)
        self.assertEqual(self.events.count("retry U"), 1)

    def test_incomplete_snapshots_cannot_be_combined(self):
        erp = Mock()
        erp.call.side_effect = [dict(rows=[trade()]), dict(rows=[trade(barcode="D")])]
        rows = {}
        held = check_orders(erp, [Mock(order="T", code=c) for c in ("C", "D")], rows)
        self.assertIn("C", held["T"])
        self.assertEqual(set(rows), {"D"})

    def test_merged_single_requires_matching_code_order_and_quantity(self):
        for row in (dict(trade(), tid="999"), dict(trade(barcode="X"), tid="123"),
                    dict(trade(num=2, barcode="C,D"), tid="456")):
            with self.subTest(row=row):
                erp = Mock()
                erp.call.side_effect = [dict(rows=[]), dict(rows=[row])]
                self.assertNotIn("C", lookup(erp, ["123&456"], {"C":"123&456"}))

    def test_all_missing_never_selects(self):
        def call(op, **kw):
            if kw.get("kind") == "orders":
                return dict(rows=[])
            return self.call(op, **kw)
        self.w.erp.call = call
        self.execute()
        self.assertNotIn("prepare", self.events)
        self.assertNotIn("ask", self.events)
        self.assertNotIn("submit", self.events)

    def test_manual_plan_before_selection(self):
        def choose(payload):
            batches, _, _ = payload
            self.assertEqual(len(batches), 1)
            self.events.append("plan")
            self.w.selection = [(0, 1)]
            self.w.reply.set()
        self.w.review_plan.connect(choose)
        with patch("connected.time.sleep"):
            self.w.execute("run", [Rule(node=True, minimum=1)], 1, "", 60, "10732", choose=True)
        self.assertLess(self.events.index("plan"), self.events.index("prepare"))
        self.assertLess(self.events.index("ask"), self.events.index("submit"))
        self.assertEqual(self.w.verified_codes, {"C"})

    def test_cancel_plan_before_selection(self):
        self.w.review_plan.connect(lambda _: self.w.reply.set())
        with self.assertRaises(InterruptedError), patch("connected.time.sleep"):
            self.w.execute("run", [Rule(node=True, minimum=1)], 1, "", 60, "10732", choose=True)
        self.assertNotIn("prepare", self.events)
        self.assertNotIn("submit", self.events)
        self.assertFalse(self.w.store.blocked())

    def test_automatic(self):
        self.execute(2)
        self.assertNotIn("ask", self.events)
        self.assertEqual(self.w.verified_codes, {"C"})

    def test_skip(self):
        self.decision = "skip"
        self.execute()
        self.assertIn("release", self.events)
        self.assertNotIn("submit", self.events)

    def test_changed_before_selection(self):
        original = self.call
        def changed(op, **kwargs):
            result = original(op, **kwargs)
            if kwargs.get("kind") == "orders" and "ready" in self.events:
                result["rows"] = [trade(lockStatus=True)]
            return result
        self.w.erp.call = changed
        self.execute(2)
        self.assertEqual(self.w.unread_batches,1)
        self.assertNotIn("prepare", self.events)
        self.assertNotIn("submit", self.events)

    def test_timeout_before_selection(self):
        original = self.call
        def timeout(op, **kwargs):
            if op == "query" and "ready" in self.events:
                raise ValueError("搜索未响应")
            return original(op, **kwargs)
        self.w.erp.call = timeout
        with self.assertRaisesRegex(ValueError, "筛选复查失败"):
            self.execute(2)
        self.assertNotIn("prepare", self.events)
        self.assertNotIn("submit", self.events)

    def test_refund_after_confirmation(self):
        self.change = dict(refundStatus=1)
        self.execute()
        self.assertEqual(self.w.unread_batches,1)
        self.assertNotIn("submit", self.events)
        self.assertIn("release", self.events)

    def test_extra_code_keeps_lock(self):
        self.detail.append(dict(barCode="D", tid="T", batchNo="N"))
        with self.assertRaisesRegex(ValueError, "保留待核实"):
            self.execute()
        self.assertTrue(self.w.store.pending())
        self.assertEqual(self.events.count("submit"), 1)

    def test_child_order_verified_and_saved(self):
        self.detail[0]["tid"] = "child"
        self.execute()
        self.assertEqual(self.w.store.db.execute("select status,batch from history").fetchall(),
                         [("已核实", "N")])
        self.assertEqual(self.events.count("submit"), 1)

    def test_unknown_commit_only_rechecks(self):
        def unknown(op, **kwargs):
            result = self.call(op, **kwargs)
            return {"commitUnknown": True} if op == "submit" else result
        self.w.erp.call = unknown
        self.execute()
        self.assertEqual(self.events.count("submit"), 1)
        self.assertEqual(self.events[-3:], ["code", "batch", "status"])
        self.assertEqual(self.w.store.db.execute("select status,batch from history").fetchone(),
                         ("已核实","N"))

    def test_unrelated_child_stays_locked(self):
        self.detail[0]["tid"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "保留待核实"):
            self.execute()
        self.assertTrue(self.w.store.pending())
        self.assertEqual(self.events.count("submit"), 1)

    def test_multi(self):
        rows = read_orders([trade(num=2, barcode="C, D", batchNo="N")], {"T"})
        self.assertEqual(set(rows), {"C","D"})
        self.assertEqual(rows["D"][0]["tid"], "T")
        with self.assertRaises(ValueError):
            read_orders([trade(num=2, barcode="C,C")], {"T"})

    def test_read_only(self):
        self.w.execute("test", [Rule(node=True)], 1, "", 60)
        self.assertIn("orders", self.events)
        self.assertNotIn("prepare", self.events)
        self.assertNotIn("submit", self.events)

class BatchPages(TestCase):
    def test_page_integrity(self):
        from pathlib import Path
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
            <body>工厂（10732） 全部结果(3)
            <input placeholder="条码，多个"><input placeholder="批次号">
            <button onclick="load(1)">搜索</button>
            <div class="el-pagination"><button class="btn-next" onclick="load(2)">下一页</button></div>
            <script>
            window.XMLHttpRequest=class extends EventTarget{
              send(body){
                this.status=200;this.responseType="json";
                this.responseURL=location.origin+"/fgapp/order/factory/trade/details/page";
                this.response={code:0,data:{list:(JSON.parse(body).pageNo===1?["A","B"]:["C"])
                  .map(barCode=>({barCode,tid:"T",batchNo:"N"}))}};
                this.dispatchEvent(new Event("load"));
              }
            };
            function load(pageNo){new XMLHttpRequest().send(JSON.stringify({pageNo,pageSize:2}))}
            </script></body>"""))
            page.goto("https://fangguo.com/factory/usual/barcode")
            page.evaluate(Path("factory_lookup.js").read_text(encoding="utf-8-sig"))
            read = """factory=>window.fgRead({scope:{factory},kind:'batch',values:['N'],
                     expires:Date.now()+10000}).catch(e=>e.message)"""
            self.assertIn("工厂编号", page.evaluate(read, "other"))
            result = page.evaluate(read, "10732")
            self.assertIsInstance(result, dict)
            self.assertEqual([x["barCode"] for x in result["rows"]], ["A","B","C"])
            page.evaluate("document.querySelector('.btn-next').disabled=true")
            self.assertIn("翻页", page.evaluate(read, "10732"))
            browser.close()
