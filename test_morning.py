from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch
from engine import Item, Store, morning_rules, plan, shift_action
from worker import Worker

now = datetime.now()


def singles(material, n):
    return [Item(material+str(i), material+str(i), "单件", material, "标准", 1, now, model="标准")
            for i in range(n)]


def multiples(material, sizes):
    return [Item(f"多件-{material}-{i}", f"多件-{material}-{i}-{j}", "多件",
                 material, "标准", 1, now, model="标准", order_total=n, product_code=material+"-标准-30x80-花")
            for i, n in enumerate(sizes) for j in range(n)]


class Morning(TestCase):
    def test_morning_holds_shaped_oil_without_blocking_followup(self):
        from dataclasses import replace
        from engine import Rule
        oil, grid = multiples("防辣椒油", [2])
        grid = replace(grid, material="双面格", product_code="双面格-标准-弧形-花")
        normal = multiples("双面格", [2])
        for shape in ("弧形33x47", "花大弧形", "小弧形", "扇形餐垫", ""):
            with self.subTest(shape=shape):
                items = [replace(oil, product_code=shape), grid, *normal]
                batches, _, skipped = plan(items, morning_rules(), now)
                self.assertEqual(skipped, [oil.order])
                self.assertEqual([x for _, b in batches for x in b], normal)
                later = Rule(reason="多件", materials="双面格,防辣椒油", minimum=1, node=True)
                self.assertEqual(len(plan(items, [later], now)[0][0][1]), 4)

    def test_morning_shape_hold_in_overview(self):
        from dataclasses import replace
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock(empty_reason="")
        data = multiples("防辣椒油", [2, 2])
        data[0] = replace(data[0], product_code="防辣椒油-标准-33x47-小弧形")
        w.erp.query.return_value = data
        w.erp.counts = (2,4)
        w.execute("morning", [morning_rules()[3]], 0, 60)
        self.assertEqual(w.erp.prepare.call_args.args[1], data[2:])
        held = [r for r in w.store.overview(str(now.date()), True) if r[1]=="异常或暂缓"]
        self.assertEqual({r[3] for r in held}, {x.code for x in data[:2]})
        self.assertTrue(all("弧形" in r[7] for r in held))

    def test_interleaved_morning_order(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        rules = morning_rules()
        ordered = [rules[i] for i in (1, 5, 0, 4)]
        def query(r, rows):
            w.erp.counts = (1, 1)
            if r.finished_kind:
                return [Item(r.finished_kind, r.finished_kind, "成品", "双面格", "标准", 1, now, kind=r.finished_kind)]
            return singles(r.materials.split(",")[0], 1)
        w.erp.query.side_effect = query
        w.erp.submit.return_value = "verified"
        from connected import ConnectedERP
        w.erp.__class__ = ConnectedERP
        w.erp.scope = {"factory": "123"}
        w.erp.period = (datetime.min, datetime.max)
        with patch("worker.factory_lookup.lookup"), patch("worker.api.recheck_selection"):
            w.execute("morning",ordered,2,60)
        self.assertEqual([c.args[0][0].code for c in w.erp.submit.call_args_list],
                         ["双面格0","多件","吸水皮革0","单件"])

    def test_morning_only_prepares_eligible_materials(self):
        from dataclasses import replace
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock(empty_reason="")
        items = singles("双面格", 10) + multiples("防辣椒油", [2, 3])
        items += [replace(x, model="裁剪有图") for x in
                  singles("防辣椒油", 4) + multiples("双面格", [2])]

        def query(rule, rows):
            found = [x for x in items if rule.matches(x)]
            w.erp.counts = (len({x.order for x in found}), len(found))
            return found

        w.erp.query.side_effect = query
        with patch("worker.datetime") as clock:
            clock.now.return_value = now.replace(hour=7, minute=55)
            w.execute("morning", morning_rules(), 0, 60)
        self.assertEqual([(c.args[0].reason, c.args[0].materials, len(c.args[1]))
                          for c in w.erp.prepare.call_args_list],
                         [("单件", "双面格", 10), ("多件", "防辣椒油", 5)])
        w.erp.submit.assert_not_called()

    def test_materials_follow_available_orders(self):
        rules = morning_rules()
        pair = {"双面格", "防辣椒油"}
        for reason in ("单件", "多件"):
            for present in (pair, {"双面格"}, {"防辣椒油"}, set()):
                with self.subTest(reason=reason, materials=present):
                    items = []
                    for material in sorted(present):
                        items.extend(singles(material, 60) if reason == "单件"
                                     else multiples(material, [2] * 30))
                    batches, waiting, skipped = plan(items, rules, now)
                    self.assertFalse(waiting or skipped)
                    self.assertEqual(sorted(x.code for _, b in batches for x in b),
                                     sorted(x.code for x in items))
                    for index, batch in batches:
                        actual = rules[index].for_items(batch)
                        self.assertEqual(actual.reason, reason)
                        self.assertEqual({x.material for x in batch}, present)
                        self.assertEqual(set(actual.materials.split(",")), present)
                    self.assertEqual(rules[1].materials, "双面格,防辣椒油")
                    self.assertEqual(rules[3].materials, "双面格,防辣椒油")

    def test_multi_material_pools(self):
        rules = morning_rules()
        # Synthetic two- and three-piece orders matching the observed batch sizes.
        items = (multiples("吸水皮革", [2]*38) + multiples("双面格", [2]*30)
                 + multiples("防辣椒油", [2]*13 + [3]))
        batches, waiting, skipped = plan(items, rules, now)
        self.assertEqual([(rules[i].layout, len(b), {x.material for x in b}) for i, b in batches],
                         [("生产", 76, {"吸水皮革"}), ("生产", 89, {"双面格", "防辣椒油"})])
        self.assertFalse(waiting or skipped)

    def test_multi_over_target_balances_whole_orders(self):
        items = multiples("吸水皮革", [2]*75)
        batches, waiting, skipped = plan(items, morning_rules(), now)
        self.assertEqual(sorted(len(b) for _, b in batches), [74, 76])
        self.assertFalse({x.order for x in batches[0][1]} & {x.order for x in batches[1][1]})
        self.assertFalse(waiting or skipped)

    def test_morning_multi_colors(self):
        from dataclasses import replace
        custom = [replace(x, color="定制") for x in multiples("双面格", [2])]
        self.assertEqual(plan(custom, morning_rules(), now)[0][0][1], custom)

    def test_standard_only_and_layout(self):
        from dataclasses import replace
        from engine import Rule, MIXED_KIND
        rules = morning_rules()
        custom = [replace(singles(m, 1)[0], color="定制", model="定制尺寸")
                  for m in ("吸水皮革", "双面格", "防辣椒油")]
        self.assertEqual(plan(custom, rules, now)[0], [])
        self.assertEqual([r.layout for r in rules], ["生产"] * 4 + ["货架成品"] * 2)
        for kind in ("单件", "多件", MIXED_KIND):
            self.assertEqual(Rule(reason=kind).layout, "生产")

    def test_morning_threshold(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        w.erp.empty_reason = ""
        t = now.replace(hour=8, minute=15)
        def query(rule, rows):
            result = singles("吸水皮革", 2) if rule.reason == "单件" and rule.materials == "吸水皮革" else []
            w.erp.counts = len(result), len(result)
            return result
        w.erp.query.side_effect = query
        with patch("worker.datetime") as clock:
            clock.now.return_value = t
            w.execute("morning", morning_rules(), 0, 60, morning_minimum=3)
            self.assertTrue(w.waiting_morning)
            w.erp.prepare.assert_not_called()
            w.execute("morning", morning_rules(), 0, 60, morning_minimum=2)
            self.assertFalse(w.waiting_morning)
            self.assertEqual(w.erp.prepare.call_count, 1)
            w.erp.submit.assert_not_called()

    def test_single_split_minimum(self):
        rule = morning_rules()[0]
        rule.target, rule.split_minimum = 110, 60
        for n, expected in [(110, [110]), (111, [56, 55])]:
            batches, waiting, skipped = plan(singles("吸水皮革", n), [rule], now)
            self.assertEqual([len(b) for _, b in batches], expected)
            self.assertFalse(waiting or skipped)
        rule.split_minimum = 16
        self.assertEqual([len(b) for _, b in plan(singles("吸水皮革", 32), [rule], now)[0]], [16, 16])

    def test_split(self):
        for n, expected in [(0, []), (1, [1]), (2, [2]), (32, [32]), (33, [33]),
                            (59, [59]), (60, [30,30]), (61, [31,30]), (150, [75,75]),
                            (165, [83,82]), (196, [98,98]), (201, [67,67,67])]:
            batches, waiting, skipped = plan(singles("吸水皮革", n), morning_rules(), now)
            self.assertEqual([len(b) for _, b in batches], expected)
            self.assertFalse(waiting or skipped)

    def test_simulation_plans_before_first_pick(self):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        def query(r, rows):
            if r.reason == "成品":
                data = [Item(r.finished_kind, r.finished_kind, "成品", "双面格",
                             "标准", 1, now, kind=r.finished_kind, model="标准")]
            elif r.reason == "多件":
                data = []
            else:
                data = singles(r.materials.split(",")[0], 188 if r.materials == "吸水皮革" else 120)
            w.erp.counts = len(data), len(data)
            return data
        w.erp.query.side_effect = query
        w.erp.prepare.side_effect = ValueError("控件不可用")
        results = {}
        w.finished_rows.connect(lambda i, rows: results.update({i: rows}))
        with self.assertRaisesRegex(ValueError, "控件不可用"):
            w.execute("morning", morning_rules(), 0, 60)
        self.assertEqual([row[1][1] for rows in results.values() for row in rows],
                         [94, 94, 60, 60, 1, 1])
        self.assertEqual(results[0][0][2], "模拟异常")
        self.assertEqual(results[len(morning_rules()) - 1][0][2], "已计划")
        w.erp.submit.assert_not_called()

    def test_flow(self):
        events = []
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.erp = Mock()
        def query(r, rows):
            events.append(r.reason)
            if r.reason == "成品":
                result = [Item("m","a","成品","双面格","定制",1,now,kind="多件",model="定制"),
                          Item("m","b","成品","吸水皮革","标准",1,now,kind="多件",model="定制"),
                          Item("s","c","成品","防辣椒油","定制",1,now,kind="单件",model="标准")]
                result = [x for x in result if r.matches(x)]
            elif r.reason == "多件":
                result = (multiples("吸水皮革", [2]*38) if r.materials == "吸水皮革"
                          else multiples("双面格", [2]*30) + multiples("防辣椒油", [2]*13 + [3]))
            elif r.materials == "吸水皮革":
                result = singles("吸水皮革", 165)
            else:
                result = singles("双面格",150) + singles("防辣椒油",8)
            w.erp.counts = len({x.order for x in result}), len(result)
            return result
        def submit(b):
            events.append((b[0].kind,len(b)))
            return str(len(events))
        w.erp.query.side_effect = query
        w.erp.submit.side_effect = submit
        from connected import ConnectedERP
        w.erp.__class__ = ConnectedERP
        w.erp.scope = {"factory": "123"}
        w.erp.period = (datetime.min, datetime.max)
        with patch("worker.factory_lookup.lookup"), patch("worker.api.recheck_selection"):
            w.execute("morning", morning_rules(), 2, 60)
        self.assertEqual(events, ["单件","单件","多件","多件",("",83),("",82),("",79),("",79),("",76),("",89),
                                  "成品","成品",("单件",1),("多件",2)])
        self.assertEqual(len(w.store.blocked()),491)

class Startup(TestCase):
    def test_old_auto_login_and_saved_plan_wait_for_operator(self):
        import tempfile
        from pathlib import Path
        from main import QApplication, Window
        from daily_plan import defaults
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Store(root / "jobs.db")
            store.put("boot_factory", "123")
            tasks = defaults(42)
            tasks[0]["kind"] = 1
            store.put("daily_tasks", tasks)
            store.db.close()
            window = Window(root)
            try:
                window.worker.factory_id = "123"
                window.observed_scope = Mock(return_value=("123", ("2026-12-25 00:00:00","2026-12-26 23:59:59")))
                window.browser = Mock()
                window.start = Mock()
                with patch("main.datetime") as clock:
                    clock.now.return_value = datetime(2026,12,26,7,52)
                    for status in ["已登录", "待登录", "已登录"]:
                        window.set_session(status)
                        window.tick()
                    self.assertEqual(window.trigger.currentText(), "手动执行")
                    self.assertEqual(window.mode.currentIndex(), 0)
                    self.assertEqual(window.tasks, defaults(42))
                    self.assertIsNone(window.schedule)
                    self.assertIsNone(window.daily)
                    window.start.assert_not_called()
                    self.assertEqual(window.execute_button.text(), "开始模拟")
                    self.assertTrue(window.keep_today.isChecked())
                    with patch("main.QMessageBox.warning") as warning:
                        window.execute_button.click()
                        warning.assert_called_once()
                        window.start.assert_not_called()
                    window.keep_today.setChecked(False)
                    window.execute_button.click()
                    window.start.assert_called_once_with("run")
                    window.start.reset_mock()
                    window.trigger.setCurrentIndex(2)
                    window.tick()
                    window.start.assert_not_called()
                    self.assertEqual(window.execute_button.text(), "启动定时计划")
                    window.execute_button.click()
                    window.start.assert_called_once()
                    self.assertEqual(window.start.call_args.args[0], "morning")
                    self.assertEqual(window.start.call_args.args[3:], (0, "08:30"))
                    window.stop()
                    window.active_task = None
                    window.start.reset_mock()
                    window.mode.setCurrentIndex(2)
                    with patch("main.confirm", return_value=True) as confirm:
                        window.execute_button.click()
                        self.assertEqual(window.start.call_args.args[1][0], 2)
                        clock.now.return_value = datetime(2026,12,26,9)
                        window.tick()
                        self.assertEqual(window.start.call_count, 2)
                        confirm.assert_called_once()
                        clock.now.return_value = datetime(2026,12,27,7)
                        window.tick()
                        self.assertIsNone(window.schedule)
                        self.assertEqual(window.start.call_count, 2)
            finally:
                window.browser = None
                window.close()
                window.store.db.close()
