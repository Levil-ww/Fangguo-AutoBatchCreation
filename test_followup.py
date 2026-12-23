from unittest import TestCase
from datetime import datetime
from engine import Rule, Item, followup_rules, morning_rules, plan


class Followup(TestCase):
    def test_legacy(self):
        legacy = [
            Rule(materials="双面格,防辣椒油"),
            Rule(materials="双面格", colors="定制"),
            Rule(reason="多件", materials="双面格"),
            Rule(reason="成品", materials="吸水皮革"),
            Rule(reason="成品", materials="双面格"),
        ]
        rules = followup_rules(legacy)
        self.assertEqual([(r.reason,r.materials,r.colors) for r in rules], [
            ("单件","双面格,防辣椒油",""),("多件","双面格",""),("成品","","")])
        self.assertEqual(legacy[0].colors,"标准")
        self.assertEqual(morning_rules()[1].colors,"标准")
        self.assertEqual(followup_rules(rules),rules)

    def test_mix(self):
        now = datetime(2026,12,23,11)
        rules = followup_rules([Rule(minimum=1),Rule(reason="成品")])
        items = [Item(str(i),str(i),reason,mat,col,1,now,kind=kind)
            for i,(reason,mat,col,kind) in enumerate([
             ("单件","双面格","标准","单件"),("单件","双面格","定制","单件"),
             ("成品","吸水皮革","标准","单件"),("成品","双面格","定制","多件")])]
        batches,waiting,skipped = plan(items,rules,now)
        self.assertEqual([(i,len(b)) for i,b in batches],[(0,2),(1,2)])
        self.assertFalse(waiting or skipped)

    def test_optional_material(self):
        import json
        from unittest.mock import Mock
        from engine import Store
        from worker import Worker
        worker = Worker(None)
        worker.store = Store(":memory:")
        self.addCleanup(worker.store.db.close)
        worker.erp = Mock()
        rules = followup_rules([Rule(materials="双面格,防辣椒油", minimum=1)])
        names = []
        worker.actual_rule.connect(lambda i, label: names.append(label))
        def query(r, rows):
            worker.erp.counts = (37,37)
            return [Item(str(i),str(i),"单件","双面格","标准",1,datetime.now(),model="标准")
                    for i in range(37)]
        worker.erp.query.side_effect = query
        worker.execute("run",rules,0,"",60)
        data = json.loads(worker.store.db.execute("select details from history").fetchone()[0])
        self.assertEqual(data["total"],37)
        self.assertEqual(data["rule"]["materials"],"双面格")
        self.assertEqual(names,["单件 · 双面格 · 不限颜色"])
        self.assertEqual(rules[0].materials,"双面格,防辣椒油")
        worker.erp.submit.assert_not_called()
