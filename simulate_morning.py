"""离线回放截图数量，只使用模拟条码和内存数据库。"""
from datetime import datetime
from engine import Item, Store, morning_rules
from worker import Worker
import json


class Replay:
    empty_reason = ""

    def __init__(self, leather, grid, finished, multi=0, oil=0):
        self.items = []
        for material, n in (("吸水皮革", leather), ("双面格", grid-oil), ("防辣椒油", oil)):
            for i in range(n):
                code = material + str(i)
                self.items.append(Item(code, code, "单件", material, "标准", 1, datetime.now(), model="标准"))
        for kind, n in (("单件", finished), ("多件", multi)):
            for i in range(n):
                order = kind + str(i if kind == "单件" else i//2)
                self.items.append(Item(order, kind+str(i), "成品", "双面格",
                                       ("标准","定制")[i%2], 1, datetime.now(), kind=kind, model="定制"))

    def query(self, rule, rows):
        found = [x for x in self.items if rule.matches(x)]
        self.counts = len({x.order for x in found}), len(found)
        return found


def replay(*args):
    w = Worker(None)
    w.store = Store(":memory:")
    w.erp = Replay(*args)
    try:
        w.execute("morning", morning_rules(), 0, "", 60)
        result = []
        for status, data in w.store.db.execute("select status,details from history order by id"):
            assert status == "模拟"
            d = json.loads(data)
            item = d["items"][0]
            label = "成品"+item["kind"] if item["kind"] else d["rule"]["materials"]
            result.append(f'{label} {d["total"]}')
        assert not w.store.blocked()
        return " → ".join(result)
    finally:
        w.store.db.close()


if __name__ == "__main__":
    for day, args in [
        ("12.19", (76+73,99,54)),
        ("12.20", (88+79,74+71,53)),
        ("12.21", (98+98,91+92,0)),
        ("12.22", (82+83,79+79,0)),
        ("12.23", (89+87,69+60,0)),
        ("补充样例", (165,150,5,6,8)),
    ]:
        print(day, replay(*args))
