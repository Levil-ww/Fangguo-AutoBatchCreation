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
RULES = followup_rules([Rule(reason="多件",minimum=1),Rule(reason="成品", minimum=1)])


class Split(TestCase):
    def test_morning_does_not_filter_shops_or_require_product_code(self):
        from engine import independent_rules, morning_rules
        e = ConnectedERP(Mock(), Mock(), Mock(), Mock())
        e.period = (NOW.replace(hour=0), NOW)
        oil = dict(PROD, 材质="防辣椒油", 型号="弧形33x47", 图号="花")
        e.call = Mock(return_value=dict(rows=[oil, dict(oil, 条码="B", 图号="")]))
        rule = morning_rules()[3]
        rule.splits = independent_rules()
        items = e.query(rule)
        e.call.assert_called_once()
        self.assertTrue(all(x.ok and not x.split_name for x in items))
        self.assertEqual(len(items), 2)

    def test_independent_priority_and_multiple_pools(self):
        from engine import independent_rules
        db = Store(":memory:")
        self.addCleanup(db.db.close)
        db.put("oil_split", dict(shops="淘宝/旧店", words="小弧形"))
        legacy, = independent_rules(db)
        self.assertEqual(legacy["shops"], "淘宝/旧店")
        specs = [dict(legacy, name="店铺专批", material="双面格", words="扇形"),
                 dict(legacy, name="通用款", material="双面格", shops="", words="扇形,圆形")]
        db.put("independent_rules", specs)
        rows = [dict(PROD, 订单号=str(i), 条码=str(i), 总件数="1", 图号=shape)
                for i, shape in enumerate(("扇形","扇形","圆形","方形"))]
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.period = (NOW.replace(hour=0),NOW)
        e.call = Mock(side_effect=[dict(rows=rows),dict(codes=["0"]),dict(rows=rows)])
        rules = [Rule(reason="多件", node=True, minimum=1, splits=independent_rules(db))]
        items = e.query(rules[0])
        batches = plan(items,rules,NOW)[0]
        self.assertEqual({rules[i].split_name:{x.code for x in b} for i,b in batches},
                         {"":{"3"}, "店铺专批":{"0"}, "通用款":{"1","2"}})
        rules[0].splits.reverse()
        self.assertEqual([x.split_name for x in e.query(rules[0])], ["通用款"]*3+[""])
        db.put("independent_rules", [])
        self.assertEqual(independent_rules(db), [])

    def test_shop_split_and_recheck(self):
        from connected import OrderChanged
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.period = (NOW.replace(hour=0),NOW)
        oil = dict(PROD, 材质="防辣椒油", 型号="裁剪有图", 图号="扇形餐垫;32.3x50CM")
        normal = dict(oil, 条码="B", 图号="长方形餐垫")
        other = dict(oil, 条码="C", 订单号="other", 总件数="1")
        rows = [oil, normal, other]
        e.call = Mock(side_effect=[dict(rows=rows), dict(codes=[oil["条码"],"B"]),
                                   dict(rows=rows), dict(codes=[])])
        rules = followup_rules([Rule(reason="多件", materials="双面格,防辣椒油", minimum=1)])
        items = e.query(rules[0])
        self.assertEqual(e.call.call_args.kwargs["shops"], ["淘宝/黑白之恋旗舰店"])
        batches, waiting, skipped = plan(items, rules, NOW)
        self.assertFalse(waiting or skipped)
        self.assertEqual([(i,{x.code for x in b}) for i,b in batches],
                         [(0,{"B","C"}),(1,{oil["条码"]})])
        with self.assertRaises(OrderChanged):
            e.prepare(rules[1],batches[1][1],None)

    def test_mixed_product_types_in_same_search(self):
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.period = (NOW.replace(hour=0),NOW)
        e.call = Mock(return_value=dict(rows=[PROD,FIN]))
        production = e.query(RULES[0])
        finished = e.query(RULES[1])
        self.assertEqual([x.code for x in production],[PROD["条码"]])
        self.assertEqual([x.code for x in finished],[FIN["条码"]])
        batches, waiting, skipped = plan(production+finished,RULES,NOW)
        self.assertEqual([(i,b[0].code) for i,b in batches],[(0,PROD["条码"]),(1,FIN["条码"])])
        self.assertFalse(waiting or skipped)

    def test_shift(self):
        self.assertEqual(shift_action(NOW.replace(hour=8,minute=29,second=59)),"morning")
        self.assertEqual(shift_action(NOW.replace(hour=8,minute=30)),"run")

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

    def test_changed_restarts_finished_query(self):
        e = ConnectedERP(Mock(), Mock(), Mock(), Mock())
        e.ensure_scope = Mock()
        e.period = (NOW.replace(hour=0), NOW)
        for msg in ("订单列表发生变化","共 8 条，缺少序号 4"):
            e.call = Mock(side_effect=[ValueError(msg), dict(rows=[FIN])])
            result = e.query(RULES[1])
            self.assertEqual([x.code for x in result if x.ok], [FIN["条码"]])
            self.assertEqual([call.kwargs["rule"]["reason"] for call in e.call.call_args_list],
                             ["成品", "成品"])
        e.call = Mock(side_effect=ValueError("订单列表发生变化"))
        with self.assertRaisesRegex(ValueError, "订单列表发生变化"):
            e.query(RULES[1])
        self.assertEqual(e.call.call_count, 2)

    def test_cut_after_verified_sibling(self):
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.ensure_scope = Mock()
        e.period = (NOW.replace(hour=0), NOW)
        e.verified_parts = {"多件":{"O":{"160730327802":2}}}
        e.call = Mock(return_value=dict(rows=[dict(PROD, 型号="裁剪有图")]))
        items = e.query(RULES[0])
        self.assertEqual([x.code for x in items if x.ok], [PROD["条码"]])
        self.assertFalse(e.gaps)
        e.call.assert_called_once()

    def test_missing_or_same_code(self):
        self.assertFalse(parse([PROD],"多件")[0].ok)
        self.assertFalse(parse([PROD],"多件",partners={"O":{"other":3}})[0].ok)
        with self.assertRaises(ValueError):
            parse([PROD],"多件",partners={"O":{PROD["条码"]:2}})

    def test_mixed_status_requires_matching_production_row(self):
        from engine import MIXED_KIND
        row = dict(PROD, 材质="镜面皮革", 挂起状态="多件单件")
        pair = [row, dict(row, 条码="2", 挂起状态="单件多件")]
        single = dict(row, 订单号="S", 条码="3", 单多="单件", 总件数="1", 材质="pu防水")
        items = parse(pair + [single], MIXED_KIND)
        self.assertEqual([x.reason for x in items if x.ok], ["多件","多件","单件"])
        self.assertTrue(parse([single], "单件")[0].ok)
        self.assertFalse(any(x.ok for x in parse([dict(d, 总件数="5") for d in pair], MIXED_KIND)))
        for change in [dict(材质="双面格"), dict(商品类型="成品"), dict(挂起状态="多件"),
                       dict(挂起状态="多件单件锁单"), dict(挂起原因="多件"), dict(审核状态="已审核")]:
            self.assertFalse(parse([dict(single, **change)], MIXED_KIND)[0].ok)

    def test_pu_mixed_query_prepare(self):
        from engine import production_rules
        rule, = production_rules([Rule(materials="pu防水,镜面皮革,镜面皮革卷材", minimum=1)])
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.ensure_scope = Mock()
        e.period = (NOW.replace(hour=0), NOW)
        single = dict(PROD, 订单号="S", 条码="1", 单多="单件",挂起状态="单件",总件数="1",材质="pu防水")
        multiple = [dict(PROD,条码=str(i),材质=m) for i,m in enumerate(["镜面皮革","镜面皮革卷材"],2)]
        for data,kind in [([single],"单件"),(multiple,"多件"),([single]+multiple,"单件和多件")]:
            e.call = Mock(side_effect=[dict(rows=data),dict(rows=data),dict(ready=True,after="生产")])
            items = e.query(rule)
            batches,waiting,skipped = plan(items,[rule],NOW)
            self.assertEqual((waiting,skipped),([],[]))
            self.assertEqual(len(batches),1)
            batch = batches[0][1]
            e.prepare(rule.for_items(batch),batch,None)
            self.assertEqual(e.call.call_args_list[1].kwargs["rule"]["reason"],kind)
            self.assertCountEqual(e.prepared["codes"],[x["条码"] for x in data])

    def test_unread_batch_skipped_before_selection(self):
        from worker import Worker
        e = ConnectedERP(Mock(),Mock(),Mock(),Mock())
        e.ensure_scope = Mock()
        e.period = (NOW.replace(hour=0), NOW)
        e.call = Mock(side_effect=[ValueError("共 8 条，缺少序号 4") for _ in range(2)] +
                      [dict(rows=[FIN]),dict(ready=True,after="货架成品"),dict(released=True)])
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = e
        w.unread_batches = 0
        batches = [(0,parse([PROD],"多件")), (1,parse([FIN],"成品"))]
        w.process_batches(batches,RULES,0,"",NOW,e.period,True)
        self.assertEqual([c.args[0] for c in e.call.call_args_list],
                         ["query","query","query","prepare","release"])
        self.assertEqual(w.unread_batches,1)
        self.assertEqual(w.simulated,{FIN["条码"]})

    def test_normal_multi_split(self):
        from engine import Item, count
        rule = Rule(reason="多件", target=100, minimum=30, node=True)
        for sizes, expected in [
            ([2]*24 + [3]*23, [58,59]),
            ([50,50], [100]),
            ([60,60,40,40], [100,100]),
            ([98,5], [5,98]),
            ([101,2], [2,101]),
            ([3]*80, [78,81,81]),
        ]:
            items = [Item(f"{i:03}",f"{i}-{j}","多件","双面格","标准",1,NOW)
                     for i,size in enumerate(sizes) for j in range(size)]
            batches,waiting,skipped = plan(items,[rule],NOW)
            self.assertEqual(sorted(count(b) for _,b in batches), expected)
            self.assertFalse(waiting or skipped)
            self.assertCountEqual([x.code for _,b in batches for x in b],[x.code for x in items])
            self.assertEqual(sum(len({x.order for x in b}) for _,b in batches),len(sizes))
        self.assertEqual(plan(items[:12],[rule],NOW)[1],items[:12])

    def test_multi_split_preview(self):
        from worker import Worker
        from engine import Item
        from unittest.mock import patch
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        items = [Item(f"{i:03}",f"{i}-{j}","多件","双面格","标准",1,NOW)
                 for i in range(47) for j in range(2+(i<23))]
        def query(*args):
            w.erp.counts = (47,117)
            return items
        w.erp.query.side_effect = query
        states = []
        w.finished_rows.connect(lambda i,rows: states.append(rows))
        with patch("worker.datetime") as clock:
            clock.now.return_value = NOW
            w.execute("run",[Rule(reason="多件",node=True)],0,"",60)
        self.assertEqual(w.erp.prepare.call_count,2)
        self.assertEqual(sorted(row[1][1] for row in states[-1]),[58,59])
        self.assertEqual([row[2] for row in states[-1]],["已模拟","已模拟"])
        w.erp.submit.assert_not_called()

    def test_quantity(self):
        items=parse([PROD,dict(PROD,条码="B")],"多件")
        self.assertEqual(plan(items,RULES,NOW,limits={0:1})[1],items)
        self.assertEqual(plan(items,RULES,NOW,limits={0:2})[0],[(0,items)])
