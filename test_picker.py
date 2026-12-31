import unittest, tempfile
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton
from main import Window
from rule_picker import ChoiceButton, RuleSync


class TestPicker(unittest.TestCase):
    def test_split_shop_cache_and_selection(self):
        from types import SimpleNamespace
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget, QListWidget, QLineEdit
        from worker import Worker
        from engine import Store

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            worker = Worker(root)
            worker.store = Store(root / "jobs.db")
            worker.erp = SimpleNamespace(scope={"factory": "A"})
            worker.remember_shops({"shops": ["淘宝/甲", "淘宝/乙"]})
            worker.remember_shops({"shops": ["淘宝/乙", "京东/丙"]})
            worker.remember_shops({"shops": []})
            worker.remember_shops({"error": "失败", "shops": ["淘宝/丁"]})
            worker.store.db.close()
            parent = QWidget()
            parent.store = Store(root / "jobs.db")
            parent.worker = Worker(root)
            parent.rules = []
            parent.worker.factory_id = "B"
            self.assertEqual(parent.worker.shop_catalog(parent.store), ("B", {}))
            parent.worker.factory_id = ""
            self.assertEqual(parent.worker.shop_catalog(parent.store)[1]["shops"], ["淘宝/乙", "京东/丙"])
            settings = dict(name="测试", material="双面格", enabled=True, shops="淘宝/甲", words="")
            observed = []

            def edit():
                dialog = app.activeModalWidget()
                listing = dialog.findChild(QListWidget)
                observed.extend(listing.item(i).text() for i in range(listing.count()))
                observed.append("未找到" in listing.item(0).toolTip())
                search = next(w for w in dialog.findChildren(QLineEdit) if "搜索" in w.placeholderText())
                search.setText("京东")
                if listing.count() == 3 and listing.item(0).isHidden():
                    listing.item(2).setCheckState(Qt.Checked)
                next(b for b in dialog.findChildren(QPushButton) if b.text() == "保存规则").click()

            QTimer.singleShot(0, edit)
            Window.edit_split(parent, parent, settings, set())
            parent.store.db.close()
            self.assertEqual(observed, ["淘宝/甲", "淘宝/乙", "京东/丙", True])
            self.assertEqual(settings["shops"], "淘宝/甲,京东/丙")

    def test_picker(self):
        app = QApplication.instance() or QApplication([])
        b = ChoiceButton("材质", "旧材质")
        b.available = ["双面格", "吸水皮革"]
        b.populate()
        b.checks["双面格"].click()
        b.checks["吸水皮革"].click()
        b.commit()
        self.assertEqual(b.value(), "双面格,吸水皮革,旧材质")
        b.clear_checks()
        b.commit()
        self.assertEqual(b.value(), "")

    def test_popup(self):
        from PySide6.QtCore import QPoint

        app = QApplication.instance() or QApplication([])
        b = ChoiceButton("颜色", "")
        b.available = ["标准", "定制"]
        b.show()
        b.menu().popup(QPoint(15, 20))
        app.processEvents()
        self.assertTrue(b.checks["标准"].isVisible())
        b.checks["标准"].click()
        b.checks["定制"].click()
        b.menu().close()
        self.assertEqual(b.value(), "标准,定制")
        b.close()

    def test_dialog(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as path:
            w = Window(Path(path))
            before = len(w.rules)
            stage = [0]

            def visit():
                d = app.activeModalWidget()
                if not d:
                    return
                sync = d.findChild(RuleSync)
                if sync and not sync.token:
                    if not stage[0]:
                        sync.mat.assign(["双面格", "吸水皮革"])
                        stage[0] = 1
                    else:
                        sync.col.assign(["标准"])
                        sync.save.click()
                        return
                QTimer.singleShot(60, visit)

            QTimer.singleShot(100, visit)
            try:
                from unittest.mock import patch
                with patch("main.confirm", return_value=True) as confirm:
                    w.edit("新增")
                    confirm.assert_called_once()
                    self.assertEqual(confirm.call_args.args[1], "规则重叠")
                self.assertEqual(len(w.rules), before + 1)
                self.assertEqual(w.rules[-1].materials, "双面格,吸水皮革")
            finally:
                w.close()
                w.store.db.close()

    def test_finished_minimum(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QSpinBox
        from engine import Rule, Store, followup_rules

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            w = Window(root)
            try:
                w.rules = followup_rules([Rule(reason="成品", minimum=1)])
                w.refresh()
                w.rt.selectRow(0)
                self.assertEqual(
                    {w.rt.item(0, j).textAlignment() for j in range(8)},
                    {int(Qt.AlignCenter)},
                )
                seen = []

                def visit():
                    d = app.activeModalWidget()
                    if not d:
                        return
                    form = d.layout()
                    minimum = next(
                        spin for spin in d.findChildren(QSpinBox)
                        if form.labelForField(spin).text() == "最低成批张数"
                    )
                    if not seen:
                        seen.append(minimum.isEnabled())
                        minimum.setValue(7)
                        next(
                            b for b in d.findChildren(QPushButton)
                            if b.text() == "保存规则"
                        ).click()
                    else:
                        seen.append(minimum.value())
                        d.reject()

                QTimer.singleShot(100, visit)
                w.edit("修改")
                self.assertEqual(seen, [True])
                self.assertEqual(w.rules[0].minimum, 7)
                self.assertEqual(w.rt.item(0, 5).text(), "7")
                QTimer.singleShot(100, visit)
                w.edit("修改")
                self.assertEqual(seen, [True, 7])
                db = Store(root / "jobs.db")
                try:
                    self.assertEqual(db.get("followup_rules", [])[0]["minimum"], 7)
                finally:
                    db.db.close()
            finally:
                w.close()
                w.store.db.close()

    def test_cache_no_auto_requests(self):
        from PySide6.QtWidgets import QDialog, QWidget, QComboBox
        from worker import Worker
        from engine import Store
        from types import SimpleNamespace

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            parent = QWidget()
            worker = Worker(root)
            worker.store = Store(root / "jobs.db")
            worker.erp = SimpleNamespace(scope={"factory": "10732"})
            worker.remember(
                "单件",
                "双面格",
                {"materials": ["双面格", "吸水皮革"], "colors": ["定制"]},
            )
            worker.remember("单件", "双面格", {"materials": [], "colors": []})
            worker.store.db.close()
            parent.store = Store(root / "jobs.db")
            worker.factory_id = ""
            d = QDialog(parent)
            reason = QComboBox(d)
            reason.addItems(["单件", "多件"])
            mat = ChoiceButton("材质", "")
            col = ChoiceButton("颜色", "")
            save = QPushButton()
            sync = RuleSync(d, worker, reason, mat, col, save)
            d.show()
            app.processEvents()
            self.assertEqual(mat.available, ["双面格", "吸水皮革"])
            reason.setCurrentIndex(1)
            self.assertFalse(mat.available)
            reason.setCurrentIndex(0)
            mat.assign(["双面格"])
            self.assertEqual(col.available[0], "定制")
            self.assertTrue(worker.queue.empty())
            self.assertTrue(save.isEnabled())
            sync.refresh.click()
            command = worker.queue.get_nowait()
            self.assertEqual(command, ("options", sync.token, "单件", "双面格"))
            sync.receive(command[1], {"error": "网络不可用"})
            self.assertTrue(save.isEnabled())
            self.assertEqual(mat.available, ["双面格", "吸水皮革"])
            d.reject()
            parent.store.db.close()
