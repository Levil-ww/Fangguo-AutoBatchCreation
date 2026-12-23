import unittest, tempfile
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton
from main import Window
from rule_picker import ChoiceButton, RuleSync


class TestPicker(unittest.TestCase):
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
                w.edit("新增")
                self.assertEqual(len(w.rules), before + 1)
                self.assertEqual(w.rules[-1].materials, "双面格,吸水皮革")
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
