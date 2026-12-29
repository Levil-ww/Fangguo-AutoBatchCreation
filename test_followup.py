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

    def test_shift_labels(self):
        self.assertEqual([r.label for r in morning_rules()], [
            "单件 · 吸水皮革 · 标准", "单件 · 双面格,防辣椒油 · 标准",
            "多件 · 吸水皮革 · 不限颜色", "多件 · 双面格,防辣椒油 · 不限颜色",
            "成品 · 单件", "成品 · 多件"])
        rules = followup_rules([Rule(reason="多件"), Rule(reason="成品")])
        self.assertEqual([r.label for r in rules], ["多件 · 双面格", "成品 · 按材质分组"])

    def test_mixed_small_batches(self):
        from engine import upgrade_mixed_rules, production_rules
        now = datetime(2026, 12, 23, 12)
        rules = upgrade_mixed_rules(followup_rules([
            Rule(materials="pu防水,镜面皮革", target=4),
            Rule(reason="多件", materials="镜面皮革"),
            Rule(reason="多件", materials="镜面皮革卷材,pu防水"),
            Rule(materials="浴室吸水植绒")]))
        self.assertEqual(len(rules), 3)
        self.assertEqual(rules[0].target, 4)
        self.assertEqual(rules[2].minimum, 30)
        items = [Item(str(i), str(i), reason, mat, "标准", 1, now, model="标准")
                 for i, (reason, mat) in enumerate([
                     ("单件", "镜面皮革"), ("单件", "镜面皮革卷材"),
                     ("单件", "pu防水"), ("多件", "镜面皮革卷材")])]
        rules = production_rules(rules)
        batches, waiting, skipped = plan(items, rules, now)
        self.assertEqual([(i, len(b)) for i, b in batches], [(0, 4)])
        self.assertFalse(waiting or skipped)
        self.assertEqual(rules[0].for_items(items).reason, "单件和多件")
        self.assertEqual(rules[0].for_items(items[-1:]).reason, "多件")
        self.assertEqual(rules[0].for_items(items[:1]).label, "单件 · 镜面皮革")
        self.assertEqual(len(plan(items[:1], rules, now)[0]), 1)

    def test_mix(self):
        now = datetime(2026,12,23,11)
        rules = followup_rules([Rule(minimum=1),Rule(reason="成品", minimum=1)])
        items = [Item(str(i),str(i),reason,mat,col,1,now,kind=kind)
            for i,(reason,mat,col,kind) in enumerate([
             ("单件","双面格","标准","单件"),("单件","双面格","定制","单件"),
             ("成品","吸水皮革","标准","单件"),("成品","双面格","定制","多件")])]
        batches,waiting,skipped = plan(items,rules,now)
        self.assertEqual([(i,len(b)) for i,b in batches],[(0,2),(1,2)])
        self.assertFalse(waiting or skipped)

    def test_chili_shop_manual_limits(self):
        from unittest.mock import Mock
        from worker import Worker
        from engine import Store
        now = datetime.now()
        def run(singles, multiples, manual=False, blocked=0):
            w = Worker(None)
            w.store = Store(":memory:")
            self.addCleanup(w.store.db.close)
            w.erp = Mock()
            w.simulated = {f"单件-{i}" for i in range(blocked)}
            entries = []
            def select(rows):
                entries.extend(rows)
                w.limits = {i:n for i,_,n in rows}
                w.reply.set()
            w.quantities.connect(select)
            def query(r, rows):
                n = singles if r.reason == "单件" else multiples
                data = [Item(f"{r.reason}-{i if r.reason == '单件' else i//2}",
                             f"{r.reason}-{i}", r.reason, "防辣椒油", "标准", 1, now,
                             product_code="防辣椒油-标准-扇形-花", split_name="防辣椒油特殊款")
                        for i in range(n)]
                data += [Item("grid-"+r.reason,"G"+r.reason,r.reason,"双面格","标准",1,now)]
                w.erp.counts = (len(data),len(data))
                return data
            w.erp.query.side_effect = query
            rules = followup_rules([Rule(reason=k, materials="双面格,防辣椒油", minimum=1)
                                    for k in ("单件","多件")])
            w.execute("run" if manual else "node",rules,0,"",60,choose=manual)
            calls = [c.args[:2] for c in w.erp.prepare.call_args_list]
            codes = [x.code for _,batch in calls for x in batch]
            self.assertEqual(len(set(codes)),singles+multiples+2-blocked)
            self.assertEqual(len(set(codes)),len(codes))
            w.erp.submit.assert_not_called()
            return [(r.reason,len(b)) for r,b in calls if r.materials == "防辣椒油"],entries

        self.assertEqual(run(20,30)[0],[("单件和多件",50)])
        self.assertEqual(run(21,30,blocked=1)[0],[("单件和多件",50)])
        self.assertEqual(run(21,30)[0],[("单件和多件",51)])
        special,entries = run(30,50,manual=True)
        self.assertEqual(special,[("单件和多件",80)])
        self.assertIn(("独立批 · 防辣椒油特殊款 · 单件和多件",80),[(label,n) for _,label,n in entries])
        self.assertEqual(run(51,0)[0],[("单件",51)])
        self.assertEqual(run(0,52)[0],[("多件",52)])
        large,_ = run(57,60)
        self.assertEqual(sorted(n for _,n in large),[58,59])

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
        self.assertEqual(names,["单件 · 双面格"])
        self.assertEqual(rules[0].materials,"双面格,防辣椒油")
        worker.erp.submit.assert_not_called()
