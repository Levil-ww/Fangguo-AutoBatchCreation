from unittest import TestCase
from unittest.mock import Mock
from datetime import datetime
from engine import morning_rules, plan, followup_rules
from connected import ConnectedERP


class Finished(TestCase):
    def setUp(self):
        self.r = followup_rules([morning_rules()[-1]])[0]
        self.e = ConnectedERP(Mock(), Mock(), Mock(), Mock())
        self.e.ensure_scope = Mock()
        self.e.period = datetime(2026,12,23), datetime(2026,12,24)
        self.rows = [dict(订单号=str(i),条码=str(i),单多="单件",商品类型="成品",
                     材质="双面格",颜色="标准",型号=model,总件数="1",挂起状态="成品",
                     审核状态="未审核",发货状态="未发货",推送时间="2026-12-23 13:42:04")
                     for i,model in enumerate(["30x180","30x140"])]

    def test_recheck(self):
        stale = [dict(d,挂起状态="单件") for d in self.rows]
        self.e.call = Mock(side_effect=[dict(rows=stale),dict(rows=self.rows)])
        self.assertEqual(sum(x.ok for x in self.e.query(self.r)),2)

    def test_persistent(self):
        self.e.call = Mock(return_value=dict(rows=[dict(d,挂起状态="锁单") for d in self.rows]))
        found = self.e.query(self.r)
        self.assertFalse(any(x.ok for x in found))
        self.assertIn("锁单",found[0].exclusion)

    def test_partial(self):
        extra = dict(self.rows[0],订单号="3",条码="3",总件数="4",单多="多件",材质="吸水皮革")
        self.e.call = Mock(return_value=dict(rows=[extra]+self.rows))
        found = self.e.query(self.r)
        batches,_,skipped = plan(found,[self.r],datetime(2026,12,23,13,46))
        self.assertEqual([len(b) for _,b in batches],[2])
        self.assertEqual(skipped,["3"])
        self.assertIn("总件数 4",found[0].exclusion)

    def test_full_codes_same_suffix(self):
        from engine import cross_rule_orders
        from order_rows import parse
        row = dict(self.rows[0], 单多="多件", 总件数="2")
        pair = [dict(row,条码=c) for c in ("160730327802","160730047802")]
        items = parse(pair,"成品")
        self.assertEqual(len(items),2)
        self.assertTrue(all(x.ok for x in items))
        only = parse(pair[:1],"成品")
        self.assertFalse(only[0].ok)
        self.assertEqual(list(cross_rule_orders({0:only,1:only}))[0][2],"跨规则仍缺条码")
        second = parse(pair[1:],"成品")
        self.assertEqual(list(cross_rule_orders({0:only,1:second}))[0][2],"跨规则已找齐")
        other = parse([dict(pair[1],订单号="other")],"成品")
        self.assertEqual(list(cross_rule_orders({0:only,1:other})),[])

    def test_morning_dropdown(self):
        single, multiple = morning_rules()[2:]
        self.assertEqual([single.finished_kind,multiple.finished_kind],["单件","多件"])
        self.assertTrue(all(not x.materials and not x.colors for x in (single,multiple)))
        self.assertEqual(followup_rules([single,multiple]),[self.r])
        self.e.call = Mock(return_value=dict(rows=self.rows))
        with self.assertRaises(ValueError):
            self.e.query(multiple)
