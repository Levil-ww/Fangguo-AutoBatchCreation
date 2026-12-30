from copy import deepcopy
from uuid import uuid4
from datetime import datetime
from PySide6.QtCore import QRect, Qt, QTime, QTimer
from PySide6.QtWidgets import *
from daily_plan import GROUPS, KINDS, defaults, resolve, timing, condition, task
from engine import node_schedule, MIXED_KIND, independent_rules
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
                        else " / ".join(r.label for r in resolve(dict(t, group=group.currentIndex()), rules, parent.owner.morning))))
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
            if not resolve(data, rules, parent.owner.morning):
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
        self.setWindowTitle("当天建批计划")
        self.resize(1000, 530)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(QLabel("调度中，停止调度后可修改计划。" if locked else
            "计划保存后每天需手动启动。每项当天最多执行一次，全部结束后自动停止。"))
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
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setFixedHeight(146)
        layout.addWidget(self.details)
        table.currentCellChanged.connect(self.show_rules)
        self.resize(1040, 705)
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

    def show_rules(self):
        i = self.table.currentRow()
        if not 0 <= i < len(self.tasks):
            self.details.clear()
            return
        t = self.tasks[i]
        rules = resolve(t, self.owner.rules, self.owner.morning)
        source = {0: "建批规则 → 早班规则", 5: "编辑任务 → 自定义规则"}.get(t["group"], "建批规则 → 后续规则")
        lines = [f'{t["name"]} · 规则预览（修改位置：{source}）']
        if t["id"] == "last":
            lines.append("尾班定时任务最迟 17:00 停止新提交，不自动补跑。未满最低张数的余单请人工处理。")
        lines.extend(rule_details(r) for r in rules)
        if any(r.reason in ("多件", MIXED_KIND) and not r.exceed for r in rules):
            lines.append("含多件的生产组超目标时按整单均分，拆出的小批可低于最低张数。")
        for spec in independent_rules(self.owner.store):
            if spec["enabled"] and any(r.allows_splits and spec["material"] in r.materials.split(",") for r in rules):
                lines.append(f"独立批 · {spec['name']} · {spec['material']} · {spec['shops'] or '全部店铺'}"
                             f" · {spec['words'] or '不限编码'} · 最低 1 张")
        if not rules:
            lines.append("没有可执行规则，请检查启用状态和材质。")
        self.details.setPlainText("\n".join(lines))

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
        self.show_rules()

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
            if not resolve(t, self.owner.rules, self.owner.morning):
                return QMessageBox.warning(self, "检查计划", t["name"] + " 没有可执行的规则")
            if t["carry"] and not any(x["enabled"] and x["start"] >= t["end"] for x in self.tasks):
                return QMessageBox.warning(self, "检查计划", t["name"] + " 没有可顺延的后续任务")
        self.accept()


def rule_details(r):
    if r.morning and r.reason == "单件":
        return f"{r.label} ｜ 每批最多 {r.target} 张，满 {2 * min(r.split_minimum, r.target)} 张起均分两批，超目标按上限均分"
    handling = "允许超量" if r.exceed else "移至下批"
    return f"{r.label} ｜ 目标 {r.target} 张 · 最低 {r.minimum} 张 · {r.cutoff} 后放行尾单 · {handling}"


def edit_morning(owner):
    from dataclasses import replace, asdict
    if owner.busy or owner.schedule:
        return QMessageBox.information(owner, "早班规则", "请先停止任务再修改。")
    dialog = QDialog(owner)
    dialog.setWindowTitle("早班规则 · 所有早班任务共用")
    layout = QVBoxLayout(dialog)
    gallery_row = QHBoxLayout()
    gallery_row.addWidget(QLabel("标准单件图库"))
    gallery_path = QLineEdit(owner.store.get("morning_gallery", ""))
    gallery_path.setClearButtonEnabled(True)
    gallery_path.setPlaceholderText("选择图库目录后启用核图，留空关闭")
    gallery_row.addWidget(gallery_path, 1)
    browse = QPushButton("选择目录…")
    def choose_gallery():
        path = QFileDialog.getExistingDirectory(dialog, "选择标准单件图库", gallery_path.text())
        if path:
            gallery_path.setText(path)
    browse.clicked.connect(choose_gallery)
    gallery_row.addWidget(browse)
    layout.addLayout(gallery_row)
    layout.addWidget(QLabel("含子目录，文件名去掉图片扩展名后须与完整商品编码一致。缺图或无法确认的标准单件本轮暂缓。"))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    pane = QWidget()
    grid = QGridLayout(pane)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setAlignment(Qt.AlignTop)
    grid.setSizeConstraint(QLayout.SetMinAndMaxSize)
    scroll.setWidget(pane)
    layout.addWidget(scroll)
    for j, name in enumerate(["启用", "类型", "材质（逗号分隔）", "颜色（空为不限）", "目标张数", "最低张数", "尾单截止", "越界处理"]):
        grid.addWidget(QLabel(name), 0, j)
    rows = []
    grid.addWidget(QLabel("执行顺序"), 0, 8, 1, 2)

    def arrange():
        for i, (_, _, widgets) in enumerate(rows, 1):
            for j, field in enumerate(widgets):
                grid.removeWidget(field)
                grid.addWidget(field, i, j)
            widgets[8].setEnabled(i > 1)
            widgets[9].setEnabled(i < len(rows))
            widgets[10].setEnabled(len(rows) > 1)

    def change(widgets, step):
        i = next(i for i, entry in enumerate(rows) if entry[2] is widgets)
        if step == 0:
            if len(rows) == 1:
                return
            rows.pop(i)
            for field in widgets:
                grid.removeWidget(field)
                field.hide()
                field.deleteLater()
        elif 0 <= i + step < len(rows):
            rows[i], rows[i+step] = rows[i+step], rows[i]
        arrange()
        if step:
            QTimer.singleShot(0, dialog, lambda: scroll.ensureWidgetVisible(widgets[1]))

    def add(r):
        enabled = QCheckBox()
        enabled.setChecked(r.enabled)
        material = QLineEdit(r.materials)
        material.setMinimumWidth(180)
        colors = QLineEdit(r.colors)
        target, minimum = QSpinBox(), QSpinBox()
        for field, value in ((target, r.target), (minimum, min(r.split_minimum, r.target) if r.reason == "单件" else r.minimum)):
            field.setRange(1, 99999)
            field.setValue(value)
        cutoff = QTimeEdit(QTime.fromString(r.cutoff, "HH:mm"))
        cutoff.setDisplayFormat("HH:mm")
        exceed = QComboBox()
        exceed.addItems(["移至下批", "允许超量"])
        exceed.setCurrentIndex(int(r.exceed))
        row = (enabled, QLabel(r.reason + r.finished_kind), material, colors, target, minimum, cutoff, exceed)
        widgets = list(row)
        for j in range(len(row)):
            if (r.finished_kind and j in (2, 3)) or (r.reason == "单件" and j >= 6):
                widgets[j] = QLabel("—")
        for label, step in (("上移", -1), ("下移", 1), ("删除", 0)):
            btn = QPushButton(label)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda checked=False, n=step: change(widgets, n))
            widgets.append(btn)
        rows.append((r, row, widgets))

    help_text = QLabel("早班不建独立批，按从上到下的顺序执行。成品不限材质。\n生产单件按核图后可用张数计算，够两批最低张数才均分，否则建一批。超过目标时优先按上限均分。\n"
                       "多件防辣椒油含弧形、扇形或编码不全时，同单生产条码暂缓至后续时段。")
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    layout.addWidget(help_text)
    layout.addWidget(buttons)
    buttons.button(QDialogButtonBox.Save).setText("保存")
    buttons.button(QDialogButtonBox.Cancel).setText("取消")
    create = buttons.addButton("新增早班规则", QDialogButtonBox.ActionRole)
    def new_row():
        from engine import Rule
        kind, ok = QInputDialog.getItem(dialog, "新增早班规则", "类型",
                                        ["单件","多件","成品单件","成品多件"], 0, False)
        if ok:
            add(Rule(reason=kind[:2], finished_kind=kind[2:], morning=True, materials="",
                     colors="标准" if kind == "单件" else "", minimum=1))
            arrange()
            QTimer.singleShot(0, dialog, lambda: scroll.ensureWidgetVisible(rows[-1][2][1]))
    create.clicked.connect(new_row)
    for r in owner.morning:
        add(r)
    arrange()
    area = owner.screen().availableGeometry()
    dialog.resize(min(grid.sizeHint().width() + 50, area.width() - 40),
                  min(grid.sizeHint().height() + 190, area.height() - 90))

    def save():
        updated = []
        def names(field):
            return ",".join(dict.fromkeys(x.strip() for x in field.text().replace("，", ",").split(",") if x.strip()))
        for r, (enabled, _, material, colors, target, minimum, cutoff, exceed), _ in rows:
            if not r.finished_kind and not names(material):
                return QMessageBox.warning(dialog, "检查材质", "生产规则的材质不能为空。")
            if minimum.value() > target.value():
                return QMessageBox.warning(dialog, "检查张数", "最低张数不得超过目标。")
            updated.append(replace(r, enabled=enabled.isChecked(), materials=names(material), colors=names(colors),
                                   target=target.value(), cutoff=cutoff.time().toString("HH:mm"),
                                   minimum=r.minimum if r.reason == "单件" else minimum.value(),
                                   split_minimum=minimum.value() if r.reason == "单件" else r.split_minimum,
                                   exceed=bool(exceed.currentIndex())))
        if not any(r.enabled for r in updated):
            return QMessageBox.warning(dialog, "检查规则", "请至少保留一条早班规则。")
        for i, r in enumerate(updated):
            if not r.enabled:
                continue
            for other in updated[:i]:
                if not other.enabled or (other.reason, other.finished_kind) != (r.reason, r.finished_kind):
                    continue
                if r.finished_kind or (set(r.materials.split(",")) & set(other.materials.split(",")) and
                                       (not r.colors or not other.colors or set(r.colors.split(",")) & set(other.colors.split(",")))):
                    return QMessageBox.warning(dialog, "规则重复", f"第 {i+1} 条与前面的启用规则重复，请调整范围或停用其中一条。")
        owner.store.put("morning_gallery", gallery_path.text().strip())
        owner.store.put("morning_rules", list(map(asdict, updated)))
        owner.morning = updated
        dialog.accept()

    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    dialog.exec()
    dialog.deleteLater()
