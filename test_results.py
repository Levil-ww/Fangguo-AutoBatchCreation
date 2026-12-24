import tempfile
from unittest import TestCase
from unittest.mock import Mock
from main import QApplication, Window, Rule, Path, Store
from engine import Item, datetime
from worker import Worker


class Results(TestCase):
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
                w.result.connect(window.set_result)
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
                                datetime.now(), model="标准",
                            )
                            for x in range(2)
                        ]
                    raise TimeoutError("Timeout 5500ms exceeded")

                w.erp.query.side_effect = query
                w.execute("run", rules, 0, "", 60)
                with __import__("unittest.mock").mock.patch("main.QApplication") as q:
                    window.copy_results()
                    lines = q.clipboard.return_value.setText.call_args.args[
                        0
                    ].splitlines()
                    self.assertEqual(len(lines), 5)
                    self.assertEqual(
                        lines[1].split("\t")[1:], ["未获取", "未获取", "材质选择超时"]
                    )
                    self.assertEqual(lines[3].split("\t")[1:], ["2", "2", "通过"])
                window.set_result(1, (5, 7), "张数待核实", "明细不符")
                self.assertEqual(window.results.item(1, 2).text(), "7")
                window.set_result(3, (0, 0), "无匹配订单", "")
                self.assertEqual(window.results.item(3, 1).text(), "0")
                w.store.db.close()
            finally:
                window.close()
                window.store.db.close()
