from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from engine import Item, Store, morning_rules
from gallery import check_gallery
from order_rows import product_code_from_row
from worker import Worker


class GalleryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "吸水皮革"
        self.folder.mkdir()
        self.name = "吸水皮革-标准-50x120-白色大理石5;50x120"
        self.item = Item("单1", "161181291701", "单件", "吸水皮革", "标准", 1,
                         datetime.now(), product_code=self.name)

    def worker(self, items):
        w = Worker(None)
        w.store = Store(":memory:")
        self.addCleanup(w.store.db.close)
        w.store.put("morning_gallery", str(self.root))
        w.erp = Mock()
        w.erp.query.side_effect = lambda r, rows: [x for x in items if r.matches(x)]
        return w

    def test_gallery_setting_round_trip(self):
        from PySide6.QtWidgets import QApplication, QWidget, QDialog, QDialogButtonBox, QLineEdit, QPushButton
        from plan_dialog import edit_morning
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        window.busy = window.schedule = False
        window.morning = morning_rules()
        window.store = Store(":memory:")
        self.addCleanup(window.store.db.close)

        def choose(dialog):
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "选择目录…").click()
            dialog.findChild(QDialogButtonBox).accepted.emit()

        with patch("plan_dialog.QFileDialog.getExistingDirectory", return_value=str(self.root)), \
                patch.object(QDialog, "exec", choose):
            edit_morning(window)
        self.assertEqual(window.store.get("morning_gallery", ""), str(self.root))

        def clear(dialog):
            field = next(f for f in dialog.findChildren(QLineEdit) if "图库" in f.placeholderText())
            self.assertEqual(field.text(), str(self.root))
            field.clear()
            dialog.findChild(QDialogButtonBox).accepted.emit()

        with patch.object(QDialog, "exec", clear):
            edit_morning(window)
        self.assertEqual(window.store.get("morning_gallery", None), "")
        window.close()

    def test_exact_match_and_scope(self):
        code = product_code_from_row(dict(材质="吸水皮革", 颜色="标准", 型号="50x120", 图号="白色大理石5;50x120"))
        self.assertEqual(code, self.name)
        for name in [code + ".txt", code + "-副本.jpg", code.split(";")[0] + ".tif", code + ".jpg.bak"]:
            (self.folder / name).touch()
        others = [replace(self.item, code=str(i), reason=r, color=c)
                  for i,(r,c) in enumerate([("成品","标准"), ("多件","标准"), ("单件","定制")])]
        data = {0:[self.item, *others]}
        check_gallery(data, self.root, Mock(), Mock())
        self.assertIn("图库缺图", data[0][0].exclusion)
        self.assertEqual(data[0][1:], others)
        (self.folder / (code + ".TIF")).touch()
        data = {0:[self.item, replace(self.item, code="空", product_code="")]}
        check_gallery(data, self.root, Mock(), Mock())
        self.assertTrue(data[0][0].ok)
        self.assertIn("商品编码缺失", data[0][1].exclusion)

    def test_offline_or_disabled(self):
        data = {0:[self.item]}
        check_gallery(data, "", Mock(), Mock())
        self.assertTrue(data[0][0].ok)
        check_gallery(data, self.root / "离线", Mock(), Mock())
        self.assertIn("读取不完整", data[0][0].exclusion)

    def test_submit_excludes_only_missing_barcode(self):
        good = self.name.replace("大理石5", "大理石4")
        (self.folder / (good + ".jpg")).touch()
        items = [replace(self.item, order=str(i), code=str(i), product_code=good) for i in range(147)]
        w = self.worker(items + [self.item])
        w.erp.submit.side_effect = ["01", "02"]
        logs = []
        w.message.connect(logs.append)
        from connected import ConnectedERP
        w.erp.__class__ = ConnectedERP
        w.erp.scope = {"factory": "123"}
        w.erp.period = (datetime.min, datetime.max)
        with patch("worker.factory_lookup.lookup"), patch("worker.api.recheck_selection"):
            w.execute("morning", morning_rules(), 2, 60)
        batches = [c.args[0] for c in w.erp.submit.call_args_list]
        self.assertEqual([len(b) for b in batches], [74,73])
        self.assertEqual([c.args[1] for c in w.erp.prepare.call_args_list], batches)
        self.assertEqual({x.code for b in batches for x in b}, {x.code for x in items})
        self.assertNotIn(self.item.code, w.store.blocked())
        self.assertTrue(any(self.item.code in s and self.name in s for s in logs))
        note = w.store.db.execute("select note from daily_seen where code=?", (self.item.code,)).fetchone()[0]
        self.assertIn("图库缺图", note)

    def test_probe_and_preview_rescan_after_adding_file(self):
        w = self.worker([self.item])
        with patch("worker.datetime") as clock:
            clock.now.return_value = self.item.pushed.replace(hour=7)
            w.execute("morning", morning_rules(), 0, 60, morning_minimum=1)
            self.assertTrue(w.waiting_morning)
            w.erp.prepare.assert_not_called()
            (self.folder / (self.name + ".psd")).touch()
            w.execute("morning", morning_rules(), 0, 60, morning_minimum=1)
            self.assertEqual(w.erp.prepare.call_args.args[1], [self.item])
            w.erp.submit.assert_not_called()
