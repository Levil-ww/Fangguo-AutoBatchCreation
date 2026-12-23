from unittest import TestCase
from unittest.mock import Mock
from datetime import datetime
from engine import morning_rules, plan
from connected import ConnectedERP


class Finished(TestCase):
    def setUp(self):
        self.r = morning_rules()[-1]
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
