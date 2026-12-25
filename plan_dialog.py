from copy import deepcopy
from uuid import uuid4
from datetime import datetime
from PySide6.QtCore import QRect, Qt, QTime, QTimer
from PySide6.QtWidgets import *
from daily_plan import GROUPS, KINDS, defaults, resolve, timing, condition, task
from engine import node_schedule
from ui_tables import DataTable, cell


class CenterCheck(QStyledItemDelegate):
    """Qt 默认把勾选框画在单元格左侧，这里改为居中绘制，命中区域同步居中。"""

    def box(self, option):
        style = option.widget.style() if option.widget else QApplication.style()
        width = style.pixelMetric(QStyle.PM_IndicatorWidth, option, option.widget)
        height = style.pixelMetric(QStyle.PM_IndicatorHeight, option, option.widget)
        rect = option.rect
        return QRect(rect.x() + (rect.width() - width) // 2,
                     rect.y() + (rect.height() - height) // 2, width, height)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        opt.features = opt.features & ~QStyleOptionViewItem.HasCheckIndicator
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)
        check = QStyleOptionViewItem(opt)
        check.rect = self.box(opt)
        check.state = check.state | (QStyle.State_On if opt.checkState == Qt.Checked else QStyle.State_Off)
        style.drawPrimitive(QStyle.PE_IndicatorItemViewItemCheck, check, painter, widget)

    def editorEvent(self, event, model, option, index):
        opt = QStyleOptionViewItem(option)
        opt.rect = self.box(option)
        return super().editorEvent(event, model, opt, index)


def select(items, index):
    field = QComboBox()
    field.addItems(items)
    field.setCurrentIndex(index)
    return field


def edit_task(parent, t, rules):
    d = QDialog(parent)
    d.setWindowTitle("编辑定时任务")
    d.setMinimumWidth(510)
    form = QFormLayout(d)
    form.setSpacing(12)
    name = QLineEdit(t["name"])
    kind = select(KINDS, t["kind"])
    form.addRow("任务名称", name)
    form.addRow("触发方式", kind)
    start, end = [QTimeEdit(QTime.fromString(t[k], "HH:mm")) for k in ("start", "end")]
    for w in start, end:
        w.setDisplayFormat("HH:mm")
    form.addRow("开始时间", start)
    form.addRow("截止时间", end)
    minimum, interval = QSpinBox(), QSpinBox()
    for w, key, limit, unit in [(minimum, "minimum", 99999, " 单"), (interval, "interval", 1440, " 分钟")]:
        w.setRange(1, limit)
        w.setSuffix(unit)
        w.setValue(t[key])
    form.addRow("可建批订单满", minimum)
    form.addRow("检查间隔", interval)
    carry = select(["跳过当天任务", "下个任务开始时按原规则执行一次"], int(t["carry"]))
    form.addRow("截止未满", carry)
    group = select(GROUPS, t["group"])
    form.addRow("建批规则", group)
    custom = QPlainTextEdit()
    custom.setPlaceholderText("每行填写类型和材质，用空格分开\n单件 双面格,防辣椒油\n多件 吸水皮革\n单件和多件 pu防水\n成品")
    custom.setPlainText("\n".join((k + " " + m).strip() for m, k in t["custom"]))
    form.addRow("自定义规则", custom)
    preview = QLabel()
    preview.setWordWrap(True)
    preview.setStyleSheet("color:#506780")
    form.addRow(preview)

    def update():
        k = kind.currentIndex()
        form.setRowVisible(end, k != 0)
        for w in minimum, interval:
            form.setRowVisible(w, k in (1, 2))
        form.setRowVisible(carry, k == 1)
        form.setRowVisible(custom, group.currentIndex() == 5)
        preview.setText("每天最多执行一次。 " + ("支持单件、多件、单件和多件、成品。" if group.currentIndex() == 5
                        else " / ".join(r.label for r in resolve(dict(t, group=group.currentIndex()), rules))))
        d.adjustSize()

    kind.currentIndexChanged.connect(update)
    group.currentIndexChanged.connect(update)
    update()

    def save():
        k = kind.currentIndex()
        a, b = start.text(), end.text() if k else start.text()
        if not name.text().strip() or (k and a >= b):
            return QMessageBox.warning(d, "检查任务", "请填写名称，截止时间须晚于开始时间，不能跨天。")
        data = dict(t, name=name.text().strip(), kind=k, start=a, end=b, minimum=minimum.value(),
                    interval=interval.value(), carry=k == 1 and bool(carry.currentIndex()), group=group.currentIndex())
        try:
            if data["group"] == 5:
                data["custom"] = []
                for line in custom.toPlainText().splitlines():
                    if not line.strip():
                        continue
                    parts = line.split(maxsplit=1)
                    if parts[0] not in ("单件", "多件", "单件和多件", "成品") or (parts[0] == "成品" and len(parts)>1):
                        raise ValueError("每行以订单类型开头，成品单独一行。")
                    data["custom"].append([parts[1] if len(parts)>1 else "", parts[0]])
            if not resolve(data, rules):
                raise ValueError("此任务没有可执行的规则")
        except ValueError as ex:
            return QMessageBox.warning(d, "检查规则", str(ex))
        t.update(data)
        d.accept()

    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Save).setText("保存")
    buttons.button(QDialogButtonBox.Cancel).setText("取消")
    buttons.accepted.connect(save)
    buttons.rejected.connect(d.reject)
    form.addRow(buttons)
    return d.exec()


class PlanDialog(QDialog):
    def __init__(self, owner, plan, locked):
        super().__init__(owner)
        self.owner, self.plan, self.locked = owner, plan, locked
        self.tasks = deepcopy(owner.tasks)
        self.setWindowTitle("每日建批计划")
        self.resize(1000, 530)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(QLabel("调度中，停止调度后可修改计划。" if locked else
            "模拟、半自动和全自动共用此计划。每天每项执行一次，已完成的任务修改后次日生效。"))
        self.table = table = DataTable(
            ["启用", "任务名称", "时间", "触发条件", "建批规则", "今日状态"],
            (7, 15, 15, 19, 15, 29), (60, 102, 110, 146, 105, 180),
        )
        table.setItemDelegateForColumn(0, CenterCheck(table))
        if locked:
            timer = QTimer(self)
            timer.timeout.connect(self.refresh_status)
            timer.start(1000)
        layout.addWidget(table)
        self.reload()
        if not locked:
            table.cellDoubleClicked.connect(lambda i, j: self.modify("编辑") if j else None)
            bar = QHBoxLayout()
            layout.addLayout(bar)
            for title in ["新增任务", "编辑", "复制", "删除", "恢复默认计划"]:
                b = QPushButton(title)
                b.clicked.connect(lambda checked=False, op=title: self.modify(op))
                bar.addWidget(b)
            if owner.store.get("times", "") or owner.store.get("nodes", []):
                b = QPushButton("导入旧设置")
                b.clicked.connect(self.import_old)
                bar.addWidget(b)
            bar.addStretch()
        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        if not locked:
            run = QPushButton("立即执行选中任务")
            run.clicked.connect(self.run_now)
            bottom.addWidget(run)
        bottom.addStretch()
        close = QPushButton("关闭" if locked else "取消")
        close.clicked.connect(self.reject)
        bottom.addWidget(close)
        if not locked:
            save = QPushButton("保存计划")
            save.setObjectName("primary")
            save.clicked.connect(self.commit)
            bottom.addWidget(save)

    def refresh_status(self):
        for i, t in enumerate(self.tasks):
            status = self.plan.status(t, datetime.now())
            if self.owner.active_task and self.owner.active_task[1]["id"] == t["id"]:
                status = "正在执行"
            item = self.table.item(i, 5)
            if item.text() != status:
                item.setText(status)
                item.setToolTip(status)

    def reload(self, selected=None):
        self.tasks.sort(key=lambda t: t["start"])
        self.table.setRowCount(len(self.tasks))
        for i, t in enumerate(self.tasks):
            values = ["", t["name"], timing(t), condition(t), GROUPS[t["group"]], self.plan.status(t, datetime.now())]
            for j, value in enumerate(values):
                item = cell(value)
                if j == 0:
                    item.setCheckState(Qt.Checked if t["enabled"] else Qt.Unchecked)
                    if self.locked:
                        item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                self.table.setItem(i, j, item)
        self.refresh_status()
        if self.tasks:
            self.table.selectRow(self.tasks.index(selected) if selected else 0)

    def sync(self):
        for i, t in enumerate(self.tasks):
            t["enabled"] = self.table.item(i, 0).checkState() == Qt.Checked

    def modify(self, op):
        self.sync()
        i = self.table.currentRow()
        if op == "恢复默认计划":
            self.tasks = defaults()
        elif op == "新增任务":
            t = task("新任务", "09:00", 1)
            if edit_task(self, t, self.owner.rules):
                self.tasks.append(t)
                return self.reload(t)
        elif i < 0:
            return
        elif op == "删除":
            self.tasks.pop(i)
        else:
            t = self.tasks[i]
            if op == "复制":
                t = dict(t, id=uuid4().hex, name=t["name"] + " 副本")
            if edit_task(self, t, self.owner.rules):
                if op == "复制":
                    self.tasks.append(t)
                return self.reload(t)
        self.reload()

    def import_old(self):
        self.sync()
        store = self.owner.store
        entries = store.get("nodes", [])
        try:
            points = node_schedule(entries)
            old = []
            for p in points:
                t = task("旧模拟 " + p, p, 5)
                t["custom"] = [[m,k] for times,m,k in entries if p in times.replace("，", ",").replace(" ", "").split(",")]
                old.append(t)
            for p in store.get("times", "").split(","):
                if QTime.fromString(p.strip(), "HH:mm").isValid():
                    old.append(task("旧定时 " + p.strip(), p.strip(), 3))
        except ValueError as ex:
            return QMessageBox.warning(self, "旧设置", str(ex))
        for t in old:
            if not any(x["name"] == t["name"] for x in self.tasks):
                self.tasks.append(dict(t, enabled=False))
        self.reload()
        QMessageBox.information(self, "导入旧设置", "已追加为停用任务，请核对规则并勾选需要的任务后保存。")

    def run_now(self):
        self.sync()
        i = self.table.currentRow()
        if i < 0 or self.tasks != self.owner.tasks:
            return QMessageBox.warning(self, "立即执行", "请先保存计划并选中任务。")
        if self.tasks[i]["enabled"]:
            self.reject()
            self.owner.run_task(self.tasks[i], self.plan, manual=True)
        else:
            QMessageBox.warning(self, "立即执行", "请先启用此任务。")

    def commit(self):
        self.sync()
        for t in self.tasks:
            if not t["enabled"]:
                continue
            if not resolve(t, self.owner.rules):
                return QMessageBox.warning(self, "检查计划", t["name"] + " 没有可执行的规则")
            if t["carry"] and not any(x["enabled"] and x["start"] >= t["end"] for x in self.tasks):
                return QMessageBox.warning(self, "检查计划", t["name"] + " 没有可顺延的后续任务")
        self.accept()
