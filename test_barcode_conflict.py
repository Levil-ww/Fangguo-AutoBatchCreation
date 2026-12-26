from dataclasses import replace
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
from engine import Item, Rule, Store, plan
from worker import Worker, reconcile_barcodes


class BarcodeConflict(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 26, 11)
        self.a = Item("A", "01", "单件", "双面格", "定制", 1, self.now)
        self.good = replace(self.a, order="B", code="02")
        self.rules = [Rule(node=True, materials="双面格", minimum=1)] * 2
        self.logs = []

    def test_both_orders_and_other_layout_held(self):
        rows = [self.a, replace(self.a, order="C"), replace(self.a, code="03", reason="成品"),
                replace(self.a, order="C", code="04"), self.good, self.good]
        batches, _, skipped = plan(rows, self.rules, self.now, merged={"A","C"})
        self.assertEqual(skipped, ["A","C"])
        self.assertEqual(batches, [(0,[self.good])])

    def test_recheck_whole_order(self):
        sibling = replace(self.a, code="03")
        for fresh in ([self.a,sibling], [self.a], [self.a,replace(sibling,ok=False)],
                      [self.a,replace(sibling,material="变更")]):
            with self.subTest(fresh=fresh):
                data = {0:[self.a,sibling],1:[replace(self.a,ok=False,exclusion="待核实")]}
                query = Mock(return_value={0:fresh,1:[self.a]})
                held = reconcile_barcodes(data,self.rules,query,self.logs.append)
                query.assert_called_once_with([0,1])
                self.assertEqual(held, set() if fresh == [self.a,sibling] else {"A"})
                self.assertTrue(all(x.ok == (not held) for row in data.values() for x in row))

    def test_run_continues_without_conflicting_order(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        w.message.connect(self.logs.append)
        w.erp.query.side_effect = [[self.a,self.good],[replace(self.a,model="变化")]]
        with patch("worker.datetime") as clock:
            clock.now.return_value = self.now
            w.execute("run",self.rules,0,"",60)
        self.assertEqual(w.erp.prepare.call_count,1)
        self.assertEqual(w.erp.prepare.call_args.args[1],[self.good])
        self.assertTrue(any(all(s in m for s in ("条码冲突 01","订单 A","规则 1","规则 2","型号")) for m in self.logs))

    def test_morning_does_not_reopen_production_or_release_held_order(self):
        query = Mock()
        phase = {1:[replace(self.a, reason="成品"), replace(self.good,reason="成品")]}
        held = reconcile_barcodes(phase, self.rules, query, self.logs.append, {0:[self.a]}, {"B"})
        query.assert_not_called()
        self.assertEqual(held, {"A","B"})
        self.assertFalse(any(x.ok for x in phase[1]))

    def test_manual_counts_only_include_verified_codes_once(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        w.erp.query.side_effect = [[self.a,self.good],[replace(self.a,ok=False)],
                                   [self.a,self.good],[self.a]]
        amounts = []
        def select(entries):
            amounts.extend(n for _,_,n in entries)
            w.limits = {k:n for k,_,n in entries}
            w.reply.set()
        w.quantities.connect(select)
        with patch("worker.datetime") as clock:
            clock.now.return_value = self.now
            w.execute("run",self.rules,0,"",60,choose=True)
        self.assertEqual(amounts,[2])
        self.assertEqual(w.erp.query.call_count,4)
        self.assertCountEqual(w.erp.prepare.call_args.args[1],[self.a,self.good])
