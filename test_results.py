import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
from main import QApplication, Window, Rule, Path, Store
from engine import Item, datetime
from worker import Worker


class Results(TestCase):
    def test_plan_counts_and_reasons(self):
        from worker import production_detail
        now = datetime(2026, 12, 25, 10, 18)
        items = [Item(str(i), str(i), "单件", "双面格", "标准", 1, now,
                      model="裁剪有图" if i < 8 else "标准") for i in range(34)]
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        def query(*_):
            w.erp.counts = (34, 34)
            return items
        w.erp.query.side_effect = query
        updates = []
        w.finished_rows.connect(lambda i, rows: updates.append(rows[0]))
        with patch("worker.datetime") as clock:
            clock.now.return_value = now
            w.execute("run", [Rule(node=True, minimum=1)], 0, "", 60)
        self.assertEqual(updates[-1][1:3], ((26,26,34), "已模拟"))
        self.assertIn("查询 34 张，计划 26 张", updates[-1][3])
        self.assertIn("裁剪有图暂缓至 10:30（8 张）", updates[-1][3])
        w.erp.submit.assert_not_called()
        missing = Item("A","X","多件","双面格","标准",1,now,ok=False,
                       partial=True, model="裁剪有图",exclusion="生产还差 1 张")
        _, detail = production_detail([missing],set(),set(),set(),set(),set(),now,False,{},Rule())
        self.assertIn("订单 A · 生产还差 1 张",detail)
        self.assertNotIn("裁剪有图暂缓",detail)

    def test_rules(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            window = Window(root)
            try:
                rules = [
                    Rule(reason=r, materials=m)
                    for m in ("双面格", "吸水皮革")
                    for r in ("单件", "多件")
                ]
                window.rules = rules
                window.reset_results("模拟运行")
                w = Worker(root)
                w.store = Store(":memory:")
                w.result.connect(window.query_result)
                w.finished_rows.connect(window.show_finished_rows)
                w.erp = Mock()
                w.erp.status.return_value = "已登录"
                w.erp.stage = "选择材质/工艺"
                w.erp.diagnosis.return_value = "材质选项超时"

                def query(r, rows):
                    if r.reason == "单件" and r.materials == "吸水皮革":
                        w.erp.counts = (2, 2)
                        return [
                            Item(
                                str(x),
                                str(x),
                                r.reason,
                                r.materials,
                                r.colors,
                                1,
                                datetime.now().replace(hour=10), model="标准",
                            )
                            for x in range(2)
                        ]
                    raise TimeoutError("Timeout 5500ms exceeded")

                w.erp.query.side_effect = query
                with patch("worker.datetime") as clock:
                    clock.now.return_value = datetime.now().replace(hour=11)
                    w.execute("run", rules, 0, "", 60)
                with patch("main.QApplication") as q:
                    window.copy_results()
                    lines = q.clipboard.return_value.setText.call_args.args[
                        0
                    ].splitlines()
                    self.assertEqual(len(lines), 5)
                    self.assertEqual(lines[0].split("\t"), ["规则","计划订单数","查询张数","计划张数","执行状态"])
                    self.assertEqual(
                        lines[1].split("\t")[1:], ["未获取", "未获取", "未获取", "材质选择超时"]
                    )
                    self.assertEqual(lines[3].split("\t")[1:], ["0", "2", "0", "未满最低 30 张"])
                window.set_result(1, (5, 7), "张数待核实", "明细不符")
                self.assertEqual(window.results.item(1, 3).text(), "7")
                window.set_result(3, (0, 0), "无匹配订单", "")
                self.assertEqual(window.results.item(3, 1).text(), "0")
                w.store.db.close()
            finally:
                window.close()
                window.store.db.close()

    def test_semi_auto_api_coverage(self):
        import api
        now = datetime.now()
        items = [Item(str(i), str(i), "单件", "双面格", "标准", 1, now) for i in range(26)]
        complete = {x.code: (dict(tid=x.order, num=1, cancelStatus=False),
                             dict(shipStatus=False, cancelStatus=False, lockStatus=False,
                                  refundStatus=False), {}, 1) for x in items}
        for retry in ({}, {"0": complete["0"]}, complete):
            w = Worker(None)
            w.store = Store(":memory:")
            self.addCleanup(w.store.db.close)
            w.erp = Mock()
            w.erp.query.side_effect = lambda rule, rows: api.enrich(items, rows)
            w.erp.diagnosis.side_effect = str
            updates = []
            w.result.connect(lambda i, counts, status, detail: updates.append(status))
            with patch.object(w, "lookup", side_effect=[{}, retry]) as lookup, patch.object(w, "process_batches") as process:
                if retry == complete:
                    w.execute("run", [Rule(minimum=1)], 1, "fake", 60)
                    self.assertEqual(sum(len(batch) for _, batch in process.call_args.args[0]), 26)
                else:
                    with self.assertRaisesRegex(api.MissingBarcodes, f"26 码.*未覆盖 {26-len(retry)} 码"):
                        w.execute("run", [Rule(minimum=1)], 1, "fake", 60)
                    self.assertEqual(updates[-1], "接口待核实")
                    process.assert_not_called()
                self.assertEqual(lookup.call_count, 2)
                w.erp.submit.assert_not_called()
