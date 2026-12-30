from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch
from connected import ConnectedERP
from engine import Rule, Store
from order_rows import parse
from test_split import NOW, PROD
from worker import Worker


class OrderChanges(TestCase):
    def setUp(self):
        self.w = Worker(None)
        self.w.store = Store(":memory:")
        self.addCleanup(self.w.store.db.close)
        self.erp = self.w.erp = ConnectedERP(Mock(), Mock(), Mock(), Mock())
        self.erp.call = Mock(return_value={"ready":True, "after":"生产", "released":True})
        self.rules = [Rule(node=True, minimum=1)]
        data = [dict(PROD, 订单号=str(i), 条码=str(i), 单多="单件", 挂起状态="单件", 总件数="1")
                for i in range(26)]
        self.batch = parse(data, "单件")
        self.messages = []
        self.w.message.connect(self.messages.append)
        self.w.unread_batches = 0

    def run_batches(self, batches, mode=0):
        self.w.process_batches([(0, b) for b in batches], self.rules, mode, "test" if mode else "", NOW, None, True)

    def test_equal_count_but_replaced_code_holds_only_changed_order(self):
        different = self.batch[:-1] + [replace(self.batch[-1], code="new")]
        following = [replace(self.batch[0], code="next", order="next")]
        self.erp.query = Mock(side_effect=[different,different,different,following])
        self.run_batches([self.batch,following])
        self.assertEqual(self.w.simulated, {"next"} | {x.code for x in self.batch[:-1]})
        prepared = [c.kwargs["codes"] for c in self.erp.call.call_args_list if c.args[0]=="prepare"]
        self.assertEqual(prepared, [[x.code for x in self.batch[:-1]], ["next"]])
        self.assertIn("25", " ".join(self.messages))
        self.assertEqual(self.w.unread_batches, 0)

    def test_keep_whole_order_and_respect_minimum(self):
        a,b,c = self.batch[:3]
        b = replace(b,order=a.order)
        self.rules = [Rule(node=True,minimum=2)]
        self.erp.query = Mock(return_value=[b,c])
        self.run_batches([[a,b,c]])
        self.erp.call.assert_not_called()
        self.assertEqual(self.w.unread_batches,1)
        self.assertEqual(self.w.held_orders,{a.order,c.order})

    def test_one_recheck_restores_same_items(self):
        different = [replace(self.batch[0], model="changed")] + self.batch[1:]
        self.erp.query = Mock(side_effect=[different,list(reversed(self.batch))])
        self.run_batches([self.batch])
        self.assertIn("型号", " ".join(self.messages))
        self.assertEqual(len(self.w.simulated),26)
        self.assertEqual(self.erp.query.call_count,2)

    def test_real_change_skips_before_selection(self):
        self.erp.query = Mock(return_value=[replace(x, ok=False) for x in self.batch])
        with patch("worker.api.fetch", return_value={}):
            self.run_batches([self.batch],2)
        self.assertEqual(self.erp.query.call_count,2)
        self.assertEqual(self.w.unread_batches,1)
        self.erp.call.assert_not_called()

    def test_missing_filter_is_not_reported_as_missing_orders(self):
        self.erp.call.return_value = dict(rows=[], note="材质无匹配项，可选：镜面皮革")
        self.run_batches([self.batch])
        self.assertEqual(self.w.unread_batches,1)
        self.assertIn("筛选复查失败"," ".join(self.messages))
        self.assertNotIn("缺少 26 个计划条码"," ".join(self.messages))
        self.assertEqual([c.args[0] for c in self.erp.call.call_args_list],["query"])

    def test_search_timeout_never_selects_real_orders(self):
        self.erp.query = Mock(side_effect=ValueError("搜索未响应"))
        with patch("worker.api.fetch",return_value={}), self.assertRaisesRegex(ValueError,"筛选复查失败"):
            self.run_batches([self.batch],2)
        self.erp.call.assert_not_called()

    def test_record_failure_releases_preview(self):
        self.erp.query = Mock(return_value=self.batch)
        with patch.object(self.w.store, "record", side_effect=ValueError("记录失败")):
            with self.assertRaisesRegex(ValueError, "记录失败"):
                self.run_batches([self.batch])
        self.assertEqual([c.args[0] for c in self.erp.call.call_args_list], ["prepare", "release"])
        self.assertFalse(self.w.simulated)

    def test_after_selection_failure_is_not_retried(self):
        self.erp.query = Mock(return_value=self.batch)
        self.erp.call.side_effect = ValueError("排版方案不一致")
        with self.assertRaisesRegex(ValueError, "排版方案不一致"):
            self.run_batches([self.batch])
        self.erp.call.assert_called_once()

    def test_preview_uses_same_api_deadline_when_rechecking(self):
        self.erp.scope = {"factory": "123"}
        self.erp.period = (NOW.replace(hour=0), NOW)
        self.erp.login = Mock()
        data = dict(PROD, 订单号="a", 条码="a", 单多="单件", 挂起状态="单件", 总件数="1")
        self.erp.call = Mock(side_effect=[
            dict(rows=[data]), dict(rows=[data]),
            dict(ready=True, before="生产", after="生产"), dict(released=True)])
        self.w.lookup = Mock(return_value={"a": (
            dict(tid="a", num=1, cancelStatus=False, lastLogisticsTime="2026-12-23T15:30:00"),
            dict(shipStatus=False, cancelStatus=False, lockStatus=False, refundStatus=False), {}, 1)})
        with patch("worker.datetime") as clock:
            clock.now.return_value = NOW
            self.w.execute("run", self.rules, 0, "test", 60)
        self.assertEqual(self.w.simulated, {"a"})
        self.assertEqual([c.args[0] for c in self.erp.call.call_args_list],
                         ["query", "query", "prepare", "release"])
