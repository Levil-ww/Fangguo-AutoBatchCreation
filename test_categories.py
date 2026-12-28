import json
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock
from engine import Rule, Store, Item, followup_rules, morning_rules, plan
from worker import Worker

def sample():
    items = []
    for mat, amount in (("防辣椒油", 2), ("吸水皮革", 46), ("双面格", 50), ("定制", 2), ("有机硅", 3)):
        for i in range(amount):
            code = str(len(items))
            items.append(Item(code, code, "成品", mat, "定制" if i%2 else "标准", 1,
                              datetime.now(), kind="多件" if i%2 else "单件", model="30x40"))
    return items


class Categories(TestCase):
    def test_finished_mixed_material_combinations(self):
        from itertools import combinations
        from worker import finished_display
        now = datetime.now()
        rules = followup_rules([Rule(reason="成品", minimum=1)])
        for n in (1,2,3):
            for mix in combinations(("镜面皮革","镜面皮革卷材","PU防水"),n):
                with self.subTest(mix=mix):
                    items = [Item(str(i),str(i),"成品",m,"标准",1,now)
                             for i,m in enumerate(("双面格","有机硅",*mix))]
                    batches, waiting, skipped = plan(items,rules,now)
                    self.assertFalse(waiting or skipped)
                    expected = [{"双面格",*mix},{"有机硅"}] if n<3 else [{"双面格"},{"有机硅"},set(mix)]
                    self.assertEqual([{x.material for x in b} for _,b in batches],expected)
                    rows = finished_display(rules[0],items,[b for _,b in batches],now=now)
                    self.assertEqual([row[1][1] for row in rows],[len(g) for g in expected])
                    for row,group in zip(rows,expected):
                        self.assertTrue(all(m in row[0] for m in group))

    def test_finished_partial_mix_same_order_and_production(self):
        now = datetime.now()
        rules = followup_rules([Rule(reason="成品", minimum=1)])
        items = [Item("A",str(i),"成品",m,"标准",1,now)
                 for i,m in enumerate(("双面格","pu防水","镜面皮革"))]
        items.append(Item("B","9","单件","镜面皮革卷材","标准",1,now))
        batches, _, skipped = plan(items,rules,now)
        self.assertEqual(batches,[(0,items[:3])])
        self.assertEqual(skipped,["B"])

    def test_finished_mix_manual_limits(self):
        worker = Worker(None)
        worker.store = Store(":memory:")
        self.addCleanup(worker.store.db.close)
        worker.erp = Mock()
        worker.erp.query.return_value = [Item(str(i),str(i),"成品",m,"标准",1,datetime.now())
                                         for i,m in enumerate(("双面格","镜面皮革","镜面皮革卷材","pu防水"))]
        choices = []
        def select(entries):
            choices.extend(entries)
            worker.limits = {key: (0 if total == 1 else 2) for key,_,total in entries}
            worker.reply.set()
        worker.quantities.connect(select)
        worker.execute("run",followup_rules([Rule(reason="成品",minimum=1)]),0,"",60,choose=True)
        self.assertEqual([total for _,_,total in choices],[1,3])
        worker.erp.prepare.assert_called_once()
        batch = worker.erp.prepare.call_args.args[1]
        self.assertEqual(len(batch),2)
        self.assertNotIn("双面格",[x.material for x in batch])

    def test_groups(self):
        items = sample()
        rules = followup_rules([Rule(reason="成品", minimum=1)])
        batches, _, _ = plan(items, rules, datetime.now())
        self.assertEqual([len(b) for _, b in batches], [98,5])
        self.assertEqual({x.material for x in batches[0][1]}, {"吸水皮革","双面格","防辣椒油"})
        self.assertEqual({x.material for x in batches[1][1]}, {"定制","有机硅"})
        morning, _, _ = plan(items, morning_rules(), datetime.now())
        self.assertEqual([len({x.kind for x in b}) for _,b in morning],[1,1])
        self.assertTrue(all(len({x.material for x in b}) == 5 for _,b in morning))

    def test_limits(self):
        worker = Worker(None)
        worker.store = Store(":memory:")
        self.addCleanup(worker.store.db.close)
        worker.erp = Mock()
        def query(r, rows):
            worker.erp.counts = (103,103)
            return sample()
        worker.erp.query.side_effect = query
        def select(entries):
            self.assertEqual([total for _,_,total in entries],[98,5])
            worker.limits = {entries[0][0]: 30, entries[1][0]: 4}
            worker.reply.set()
        worker.quantities.connect(select)
        worker.execute("run",followup_rules([Rule(reason="成品", minimum=1)]),0,"",60,choose=True)
        records = [json.loads(d) for d, in worker.store.db.execute("select details from history order by id")]
        self.assertEqual([d["total"] for d in records],[30,4])
        self.assertEqual(worker.erp.query.call_count,1)
        self.assertTrue(all(not d["rule"]["materials"] for d in records))
        worker.erp.submit.assert_not_called()

    def test_finished_table(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from main import Window, QApplication
        from worker import finished_display
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp:
            win = Window(Path(temp))
            try:
                rules = followup_rules([Rule(reason="成品", minimum=1), Rule(materials="吸水皮革")])
                win.reset_results("模拟", rules)
                worker = Worker(None)
                worker.store = Store(":memory:")
                worker.erp = Mock()
                worker.erp.empty_reason = ""
                worker.result.connect(win.query_result)
                worker.actual_rule.connect(win.show_actual_rule)
                worker.finished_rows.connect(win.show_finished_rows)
                def query(rule, rows):
                    data = sample() if rule.reason == "成品" else []
                    worker.erp.counts = (len(data),len(data))
                    return data
                worker.erp.query.side_effect = query
                worker.execute("run", rules, 0, "", 60)
                worker.store.db.close()
                def table_rows():
                    return [[win.results.item(i,j).text() for j in range(5)]
                            for i in range(win.results.rowCount())]
                self.assertEqual(table_rows()[:2], [
                    ["成品 · 防辣椒油、吸水皮革、双面格","98","98","98","已模拟"],
                    ["成品 · 定制、有机硅","5","5","5","已模拟"]])
                self.assertEqual(table_rows()[2][4],"无匹配订单")
                items = sample()[:98]
                win.show_finished_rows(0,finished_display(rules[0],items,[items[:60],items[60:]]))
                self.assertEqual([row[3] for row in table_rows()],["60","38","0","0"])
                self.assertEqual([row[2] for row in table_rows()],["98","同上","0","0"])
                win.query_result(1,(3,3),"通过","")
                self.assertEqual(table_rows()[3][3],"3")
                win.show_finished_rows(0,finished_display(rules[0],items,[items]))
                self.assertEqual([row[3] for row in table_rows()],["98","0","3"])
                worker.erp.submit.assert_not_called()
            finally:
                win.close()
                win.store.db.close()
