from uuid import uuid4
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QPushButton,
    QWidgetAction,
    QMenu,
    QWidget,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QCheckBox,
    QScrollArea,
    QInputDialog,
    QHBoxLayout,
    QSizePolicy,
)
from engine import MIXED_KIND, PRODUCTION_KINDS, reason_set


class ChoiceButton(QPushButton):
    changed = Signal()

    def __init__(self, title, initial):
        super().__init__()
        self.title = title
        self.current = list(dict.fromkeys(filter(None, initial.split(","))))
        self.available = []
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(300)
        self.setStyleSheet("QPushButton{text-align:left;padding-right:24px}")
        menu = QMenu(self)
        self.setMenu(menu)
        self.host = QWidget(menu)
        layout = QVBoxLayout(self.host)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索" + title)
        layout.addWidget(self.search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll)
        bar = QHBoxLayout()
        for name, fn in [
            ("清空", self.clear_checks),
            ("手动补充", self.extra),
            ("完成", menu.close),
        ]:
            btn = QPushButton(name)
            btn.setAutoDefault(False)
            btn.clicked.connect(fn)
            bar.addWidget(btn)
        layout.addLayout(bar)
        action = QWidgetAction(menu)
        action.setDefaultWidget(self.host)
        menu.addAction(action)
        self.checks = {}
        self.search.textChanged.connect(self.filter)
        menu.aboutToShow.connect(self.populate)
        menu.aboutToHide.connect(self.commit)
        self.render()

    def populate(self):
        self.host.setFixedWidth(max(self.width(), 335))
        self.search.clear()
        self.checks = {}
        pane = QWidget()
        layout = QVBoxLayout(pane)
        for value in dict.fromkeys(self.available + self.current):
            cb = QCheckBox(
                value if value in self.available else value + "   （保留项）"
            )
            cb.setChecked(value in self.current)
            cb.setMinimumHeight(26)
            self.checks[value] = cb
            layout.addWidget(cb)
        if not self.checks:
            layout.addWidget(QLabel("暂无选项，可同步方果或手动补充"))
        layout.addStretch()
        self.scroll.setWidget(pane)
        self.scroll.setFixedHeight(min(230, max(70, len(self.checks) * 34 + 24)))
        QTimer.singleShot(0, self.search, self.search.setFocus)

    def filter(self, s):
        for v, cb in self.checks.items():
            cb.setVisible(s.casefold() in v.casefold())

    def clear_checks(self):
        for cb in self.checks.values():
            cb.setChecked(False)

    def extra(self):
        self.menu().close()
        value, ok = QInputDialog.getText(
            self, "补充" + self.title, "填写方果名称，多个用逗号分隔"
        )
        if ok:
            more = [x.strip() for x in value.replace("，", ",").split(",") if x.strip()]
            self.assign(list(dict.fromkeys(self.current + more)))

    def render(self):
        s = "、".join(self.current) or "请选择" + self.title + "（可多选）"
        self.setText(
            self.fontMetrics().elidedText(s, Qt.ElideRight, max(240, self.width() - 38))
        )
        self.setToolTip(s)

    def assign(self, values):
        changed = set(values) != set(self.current)
        self.current = values
        self.render()
        if changed:
            self.changed.emit()

    def commit(self):
        self.assign([v for v, cb in self.checks.items() if cb.isChecked()])

    def value(self):
        return ",".join(self.current)


class ReasonPicker(QWidget):
    """挂起原因多选：单件、多件可同时选中；成品是排版维度，不能与生产混选。"""

    currentTextChanged = Signal(str)

    def __init__(self, value="单件"):
        super().__init__()
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        self.boxes = {}
        for name in (*PRODUCTION_KINDS, "成品"):
            box = QCheckBox(name)
            box.setMinimumHeight(26)
            box.toggled.connect(self.sync)
            self.boxes[name] = box
            line.addWidget(box)
        line.addStretch()
        self.current = ""
        self.setCurrentText(value)

    def sync(self, *_):
        sender = self.sender()
        if sender is not None and sender.isChecked():
            others = ("成品",) if sender is not self.boxes["成品"] else PRODUCTION_KINDS
            for name in others:
                box = self.boxes[name]
                if box.isChecked():
                    box.blockSignals(True)
                    box.setChecked(False)
                    box.blockSignals(False)
        value = self.currentText()
        if value != self.current:
            self.current = value
            self.currentTextChanged.emit(value)

    def currentText(self):
        picked = [name for name in PRODUCTION_KINDS if self.boxes[name].isChecked()]
        if picked:
            return MIXED_KIND if len(picked) == len(PRODUCTION_KINDS) else picked[0]
        return "成品" if self.boxes["成品"].isChecked() else ""

    def setCurrentText(self, value):
        picked = reason_set(value)
        for name, box in self.boxes.items():
            box.blockSignals(True)
            box.setChecked(name in picked)
            box.blockSignals(False)
        self.current = self.currentText()


class RuleSync(QWidget):
    def __init__(self, dialog, worker, reason, mat, col, save):
        super().__init__(dialog)
        self.worker, self.reason, self.mat, self.col, self.save = (
            worker,
            reason,
            mat,
            col,
            save,
        )
        self.dialog = dialog
        self.token = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color:#30597b;font-size:13px")
        layout.addWidget(self.note, 1)
        self.refresh = QPushButton("同步方果")
        self.refresh.setAutoDefault(False)
        layout.addWidget(self.refresh)
        self.refresh.clicked.connect(self.fetch)
        self.worker.options_ready.connect(self.receive)
        reason.currentTextChanged.connect(self.local)
        mat.changed.connect(self.local)
        dialog.finished.connect(self.disconnect_sync)
        self.local()

    def local(self, *_):
        store = self.dialog.parent().store
        reason = self.reason.currentText()
        factory = self.worker.factory_id or store.get("last_option_factory", "")
        catalog = store.get("options:" + factory + ":" + reason, {})
        rules = store.get("followup_rules", store.get("rules", []))
        preferred = [r for r in rules if reason_set(r["reason"]) & reason_set(reason)]

        def values(field):
            return [x for r in preferred + rules for x in r[field].split(",") if x]

        self.mat.available = list(
            dict.fromkeys(catalog.get("materials", []) + values("materials"))
        )
        key = ",".join(sorted(self.mat.current))
        colors = catalog.get("by_material", {}).get(key, [])
        self.col.available = list(
            dict.fromkeys(
                colors + catalog.get("colors", []) + values("colors") + ["标准", "定制"]
            )
        )
        stamp = catalog.get("updated")
        self.note.setText(
            f"本地选项 · 工厂 {factory} · 更新于 {stamp}"
            if stamp
            else "使用已有材质，缺少选项时可同步。"
        )

    def disconnect_sync(self, *_):
        self.worker.options_ready.disconnect(self.receive)

    def enable(self, value):
        for w in (self.mat, self.col, self.reason, self.refresh, self.save):
            w.setEnabled(value)

    def fetch(self, *_):
        if not self.dialog.isVisible():
            return
        if self.token:
            return
        self.token = uuid4().hex
        self.enable(False)
        self.note.setText("正在手动同步方果选项…")
        self.worker.queue.put(
            ("options", self.token, self.reason.currentText(), self.mat.value())
        )

    def receive(self, token, data):
        if token != self.token:
            return
        self.token = None
        self.enable(True)
        if data.get("error"):
            self.note.setText("同步失败，保留本地选项。" + data["error"])
            return
        self.local()
        self.note.setText(
            f"本次方果返回 {len(data['materials'])} 种材质"
            + (f"、{len(data['colors'])} 种颜色" if self.mat.current else "")
            + "，已保留历史选项。"
        )
