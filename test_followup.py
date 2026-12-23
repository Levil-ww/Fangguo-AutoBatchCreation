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
