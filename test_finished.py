from unittest import TestCase
from unittest.mock import Mock
from dataclasses import replace
from datetime import datetime
from engine import Item, Rule, count, morning_rules, plan, followup_rules, cross_rule_ready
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
        self.assertEqual([len(b) for _,b in batches],[3])
        self.assertEqual(skipped,[])
        self.e.call.assert_called_once()
        api = {extra["条码"]: (dict(tid="3", num=4, cancelStatus=False),
                dict(shipStatus=False, lockStatus=False, cancelStatus=False, refundStatus=False), {}, 1)}
        from order_rows import parse
        self.assertTrue(parse([extra],"成品",api)[0].ok)
        api["3"][1]["lockStatus"] = True
        self.assertFalse(parse([extra],"成品",api)[0].ok)
        self.assertFalse(parse([dict(extra, 挂起状态="锁单")],"成品")[0].ok)

    def test_finished_group_short_orders(self):
        # 合成 38 张完整订单和 31 张各缺同单其他商品的成品。
        rows = [dict(self.rows[0], 订单号=str(i), 条码=str(i),
                     总件数="1" if i < 38 else "2") for i in range(69)]
        self.e.call = Mock(return_value=dict(rows=rows))
        items = self.e.query(self.r)
        batches, waiting, skipped = plan(items,[self.r],datetime(2026,12,23,14))
        self.assertEqual([len(b) for _,b in batches],[69])
        self.assertFalse(waiting or skipped)
        self.e.call.assert_called_once()

    def test_full_codes_same_suffix(self):
        from engine import cross_rule_orders
        from order_rows import parse
        row = dict(self.rows[0], 单多="多件", 总件数="2")
        pair = [dict(row,条码=c) for c in ("160730327802","160730047802")]
        items = parse(pair,"成品")
        self.assertEqual(len(items),2)
        self.assertTrue(all(x.ok for x in items))
        only = parse(pair[:1],"成品")
        self.assertTrue(only[0].ok)
        self.assertEqual(list(cross_rule_orders({0:only,1:only}))[0][2],"跨规则仍缺条码")
        second = parse(pair[1:],"成品")
        self.assertEqual(list(cross_rule_orders({0:only,1:second}))[0][2],"跨规则已找齐")
        other = parse([dict(pair[1],订单号="other")],"成品")
        self.assertEqual(list(cross_rule_orders({0:only,1:other})),[])

    def test_morning_dropdown(self):
        single, multiple = morning_rules()[-2:]
        self.assertEqual([single.finished_kind,multiple.finished_kind],["单件","多件"])
        self.assertTrue(all(not x.materials and not x.colors for x in (single,multiple)))
        self.assertEqual(followup_rules([single,multiple]),[self.r])
        self.e.call = Mock(return_value=dict(rows=self.rows))
        with self.assertRaises(ValueError):
            self.e.query(multiple)

    def test_single_partner_lookup(self):
        fin = dict(self.rows[0], 总件数="2")
        partner = dict(fin, 挂起状态="单件", 商品类型="半成品", 单多="单件", 条码="single-1")
        self.e.call = Mock(
            side_effect=lambda op, rule: dict(rows=[partner] if rule["reason"] == "单件" else [fin])
        )
        self.assertEqual([(x.order, x.ok) for x in self.e.query(self.r)], [("0", True)])

    def test_finished_minimum(self):
        # 成品规则的最低张数按配置生效：不足则等待，达到下限或过尾单截止立即建批。
        now = datetime(2026, 12, 23, 14)
        rule = followup_rules([Rule(reason="成品", minimum=20)])[0]
        self.assertEqual(rule.minimum, 20)
        few = [Item(str(i), str(i), "成品", "双面格", "标准", 1, now, kind="单件")
               for i in range(5)]
        batches, waiting, skipped = plan(few, [rule], now)
        self.assertEqual((batches, len(waiting), skipped), ([], 5, []))
        batches, waiting, _ = plan(few, [rule], now.replace(hour=17, minute=1))
        self.assertEqual(([count(b) for _, b in batches], waiting), ([5], []))
        more = few + [Item(f"x{i}", f"x{i}", "成品", "双面格", "标准", 1, now, kind="单件")
                      for i in range(15)]
        batches, waiting, _ = plan(more, [rule], now)
        self.assertEqual(([count(b) for _, b in batches], waiting), ([20], []))

    def test_cross_rule_batch(self):
        now = datetime(2026, 12, 23, 13, 46)
        prod = Item("O", "A", "单件", "双面格", "", 1, now, ok=False, partial=True, order_total=2)
        fin = Item("O", "B", "成品", "", "", 1, now, ok=False, partial=True, order_total=2)
        rules = [followup_rules([Rule(reason="单件", materials="双面格", minimum=1)])[0], self.r]
        merged = cross_rule_ready([prod, fin], {0: [prod], 1: [fin]})
        self.assertEqual(merged, {"O"})
        batches, waiting, skipped = plan([prod, fin], rules, now, merged=merged)
        self.assertEqual([(i, b[0].code) for i, b in batches], [(0, "A"), (1, "B")])
        self.assertTrue(all(len({x.reason for x in b}) == 1 for _, b in batches))
        self.assertEqual((waiting, skipped), ([], []))

    def test_cross_rule_keeps_locked(self):
        now = datetime(2026, 12, 23, 13, 46)
        prod = Item("O", "A", "单件", "双面格", "", 1, now, ok=False, partial=True, order_total=2)
        fin = Item("O", "B", "成品", "", "", 1, now, ok=False, partial=True, order_total=2)
        locked = replace(fin, partial=False)
        merged = cross_rule_ready([prod, locked], {0: [prod], 1: [locked]})
        self.assertEqual(merged, set())
        rules = [followup_rules([Rule(reason="单件", materials="双面格", minimum=1)])[0], self.r]
        self.assertEqual(plan([prod, locked], rules, now, merged=merged)[0], [])

    def test_built_finished_offsets_production(self):
        # 2 张半成品 + 1 张成品：成品先单独建批后，生产按 3 - 1 = 2 张判定为齐，无需补查成品。
        now = datetime(2026, 12, 23, 13, 46)
        rule = followup_rules([Rule(reason="多件", materials="双面格", minimum=1)])[0]
        row = dict(self.rows[0], 订单号="P", 条码="p1", 单多="多件", 商品类型="半成品",
                   挂起状态="多件", 材质="双面格", 总件数="3")
        rows = [row, dict(row, 条码="p2")]
        api = {code: (dict(tid="P", num=3, cancelStatus=False),
                      dict(shipStatus=False, lockStatus=False, cancelStatus=False, refundStatus=False), {}, 1)
               for code in ("p1", "p2")}
        e = ConnectedERP(Mock(), Mock(), Mock(), Mock())
        e.ensure_scope = Mock()
        e.period = (now.replace(hour=0), now)
        e.verified_parts = {"成品": {}, "多件": {}}
        e.call = Mock(return_value=dict(rows=rows))
        pending = e.query(rule, api)
        self.assertFalse(any(x.ok for x in pending))
        self.assertEqual(e.gaps, {"P": 1})
        self.assertEqual(e.call.call_count, 3)
        e.verified_parts = {"成品": {"P": {"f1": 3}}, "多件": {}}
        e.partner_cache.clear()
        e.call.reset_mock()
        found = e.query(rule, api)
        self.assertTrue(all(x.ok for x in found))
        self.assertFalse(e.gaps)
        e.call.assert_called_once()
        batches, waiting, skipped = plan(found, [rule], now)
        self.assertEqual([count(b) for _, b in batches], [2])
        self.assertFalse(waiting or skipped)
        locked = {code: (value[0], dict(value[1], lockStatus=True), value[2], value[3])
                  for code, value in api.items()}
        self.assertFalse(any(x.ok for x in e.query(rule, locked)))

    def test_node_splits_materials_without_merge(self):
        from unittest.mock import patch
        from engine import Store
        from worker import Worker
        now = datetime(2026, 12, 23, 13, 46)
        rules = [
            followup_rules([Rule(reason="单件", materials="双面格", minimum=1)])[0],
            followup_rules([Rule(reason="单件", materials="吸水皮革", minimum=1)])[0],
        ]
        data = [Item("O", "A", "单件", "双面格", "", 1, now, ok=False, partial=True, order_total=3),
                Item("O", "B", "单件", "双面格", "", 1, now, ok=False, partial=True, order_total=3),
                Item("O", "C", "单件", "吸水皮革", "", 1, now, ok=False, partial=True, order_total=3)]
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        def query(r, rows):
            found = [x for x in data if r.matches(x)]
            w.erp.counts = (len({x.order for x in found}), len(found))
            return found
        w.erp.query.side_effect = query
        messages = []
        w.message.connect(messages.append)
        with patch("worker.datetime") as clock:
            clock.now.return_value = now
            w.execute("node", rules, 0, "", 60)
        self.assertEqual(
            [(c.args[0].materials, [x.code for x in c.args[1]])
             for c in w.erp.prepare.call_args_list],
            [("双面格", ["A", "B"]), ("吸水皮革", ["C"])])
        self.assertTrue(any("跨规则已找齐 1 单" in m for m in messages))
        self.assertFalse(any("待合并" in m for m in messages))
        w.erp.submit.assert_not_called()

    def test_cross_rule_same_layout_splits(self):
        now = datetime(2026, 12, 23, 13, 46)
        grid = [Item("O", code, "单件", "双面格", "", 1, now, ok=False, partial=True, order_total=3)
                for code in ("A", "B")]
        leather = Item("O", "C", "单件", "吸水皮革", "", 1, now, ok=False, partial=True, order_total=3)
        rules = [
            followup_rules([Rule(reason="单件", materials="双面格", minimum=1)])[0],
            followup_rules([Rule(reason="单件", materials="吸水皮革", minimum=1)])[0],
        ]
        merged = cross_rule_ready(grid + [leather], {0: grid, 1: [leather]})
        self.assertEqual(merged, {"O"})
        batches, waiting, skipped = plan(grid + [leather], rules, now, merged=merged)
        self.assertFalse(waiting or skipped)
        self.assertEqual([(i, len(b)) for i, b in batches], [(0, 2), (1, 1)])
        self.assertEqual([{x.material for x in b} for _, b in batches],
                         [{"双面格"}, {"吸水皮革"}])
