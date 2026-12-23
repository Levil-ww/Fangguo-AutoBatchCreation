from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock
from engine import Rule, Store, plan, followup_rules, shift_action
from connected import ConnectedERP
from order_rows import parse

NOW = datetime(2026,12,23,14)
PROD = dict(订单号="O",条码="160730327801",挂起状态="多件",审核状态="未审核",单多="多件",
            商品类型="半成品",材质="双面格",颜色="定制",型号="定制",推送时间="2026-12-23 12:00:00",总件数="2")
FIN = dict(PROD,条码="160730327802",挂起状态="成品",商品类型="成品")
RULES = followup_rules([Rule(reason="多件",minimum=1),Rule(reason="成品")])


class Split(TestCase):
    def test_shift(self):
        self.assertEqual(shift_action(NOW.replace(hour=8,minute=19,second=59)),"morning")
        self.assertEqual(shift_action(NOW.replace(hour=8,minute=20)),"run")

    def test_partner_lookup_and_api(self):
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.ensure_scope=Mock()
        e.period=(NOW.replace(hour=0),NOW)
        e.call=Mock(side_effect=lambda op,rule:dict(rows=[FIN if rule["reason"]=="成品" else PROD]))
        api = {d["条码"]:(dict(tid="O",num=2,cancelStatus=False),
                       dict(shipStatus=False,lockStatus=False,cancelStatus=False,refundStatus=False),{},1)
               for d in (PROD,FIN)}
        items = e.query(RULES[0],api)+e.query(RULES[1],api)
        batches,waiting,skipped = plan(items,RULES,NOW)
        self.assertEqual([(i,b[0].code) for i,b in batches],[(0,PROD["条码"]),(1,FIN["条码"])])
        self.assertEqual((waiting,skipped),([],[]))
        self.assertEqual(len(plan(items,RULES,NOW,blocked={FIN["条码"]})[0]),1)
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        job=store.record(RULES[1],items[1:],factory="A")
        self.assertFalse(store.verified_parts("A")["成品"])
        store.finish(job,"001")
        self.assertFalse(store.verified_parts("B")["成品"])
        self.assertEqual(store.verified_parts("A")["成品"]["O"],{FIN["条码"]:2})

    def test_missing_or_same_code(self):
        self.assertFalse(parse([PROD],"多件")[0].ok)
        self.assertFalse(parse([PROD],"多件",partners={"O":{"other":3}})[0].ok)
        with self.assertRaises(ValueError):
            parse([PROD],"多件",partners={"O":{PROD["条码"]:2}})

    def test_quantity(self):
        items=parse([PROD,dict(PROD,条码="B")],"多件")
        self.assertEqual(plan(items,RULES,NOW,limits={0:1})[1],items)
        self.assertEqual(plan(items,RULES,NOW,limits={0:2})[0],[(0,items)])
