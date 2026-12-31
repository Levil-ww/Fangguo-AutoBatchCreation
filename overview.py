from collections import Counter
from datetime import datetime
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)
from ui_tables import DataTable, StatusDelegate, cell
from image_pull import pull_label


PAGE_SIZE = 100


def group_key(row):
    return row[6], row[1], row[4]


def summarize(items):
    groups = {}
    for row in items:
        groups.setdefault(group_key(row), []).append(row)
    priority = {"待核实": 0, "异常或暂缓": 1, "未入批": 2}
    return sorted(groups.items(), key=lambda pair: (
        priority.get(pair[0][1], 3), -len(pair[1]), pair[0]))


def batch_count(rows):
    pending = sum(r[3] is None for r in rows)
    if pending and pending == len(rows):
        return f"{pending:,} 批 · 套图待同步"
    done = sum(r[3][0] for r in rows if r[3])
    total = sum(r[3][1] for r in rows if r[3])
    return f"{len(rows):,} 批 · 套图 {done:,}/{total:,}" + (f" · {pending} 批待同步" if pending else "")


class BatchTable(DataTable):
    """批次整表更新，只在填表结束或可用宽度变化时计算换行高度。"""

    def __init__(self, headers, weights, minimums):
        super().__init__(headers, weights, minimums)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)

    def resizeEvent(self, event):
        before = [self.columnWidth(i) for i in range(self.columnCount())]
        super().resizeEvent(event)
        if any(self.columnWidth(i) != width for i, width in enumerate(before)):
            self.resizeRowsToContents()


class DayOverview(QWidget):
    """当日条码台账及本机与 ERP 合并后的批次列表。"""

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.factory = None
        self.batch_notice = ""
        self.rows = []
        self.version = None
        self.group = None
        self.page = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        bar = QHBoxLayout()
        self.title = QLabel()
        self.title.setStyleSheet("font-size:18px;font-weight:bold;color:#163865")
        bar.addWidget(self.title)
        bar.addStretch()
        self.mode = QComboBox()
        self.mode.addItems(["真实建批", "模拟运行", "ERP 今日批次"])
        self.mode.currentIndexChanged.connect(self.change_mode)
        bar.addWidget(self.mode)
        self.batch_sync = QPushButton("立即同步批次")
        self.batch_sync.setToolTip("从方果 ERP 批次管理读取今日批次")
        bar.addWidget(self.batch_sync)
        self.pull = QPushButton("开启自动拉图")
        bar.addWidget(self.pull)
        self.pull_status = QLabel()
        layout.addWidget(self.pull_status)
        self.pull_status.hide()
        self.pull_counts = {}
        reload_button = QPushButton("刷新")
        reload_button.clicked.connect(self.reload)
        bar.addWidget(reload_button)
        layout.addLayout(bar)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.hide()
        layout.addWidget(self.feedback)
        cards = QHBoxLayout()
        self.metrics = QButtonGroup(self)
        for index, color in enumerate(["#155ac0", "#08755d", "#335681", "#a15400", "#b43428", "#176e86"]):
            button = QPushButton()
            button.setCheckable(True)
            button.setMinimumHeight(78)
            button.setStyleSheet(
                "QPushButton{background:white;font-size:16px;font-weight:bold;color:" + color +
                ";border:1px solid #ccd9e7;border-radius:8px;padding:8px}"
                "QPushButton:hover{border-color:#659be8}"
                "QPushButton:checked{background:#eaf3ff;border:2px solid #1966cb}")
            cards.addWidget(button, 1)
            self.metrics.addButton(button, index)
        self.metrics.button(0).setChecked(True)
        self.metrics.idClicked.connect(self.show_summary)
        layout.addLayout(cards)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#506780")
        layout.addWidget(self.hint)
        tools = QHBoxLayout()
        self.back = QPushButton("返回汇总")
        self.back.clicked.connect(self.show_summary)
        tools.addWidget(self.back)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("查订单号、条码、材质、批次号或未入批原因")
        self.search.textChanged.connect(self.reset_page)
        tools.addWidget(self.search, 1)
        self.counter = QLabel()
        tools.addWidget(self.counter)
        self.copy = QPushButton("复制筛选订单号")
        self.copy.clicked.connect(self.copy_orders)
        tools.addWidget(self.copy)
        layout.addLayout(tools)
        self.summary = DataTable(
            ["状态", "材质", "订单数", "张数", "工厂", "最近记录", "明细"],
            (17, 23, 12, 12, 12, 12, 12), (118, 110, 84, 80, 76, 90, 96), compact=True)
        self.summary.setItemDelegateForColumn(0, StatusDelegate(self.summary))
        self.summary.cellDoubleClicked.connect(self.open_group)
        self.summary.cellClicked.connect(self.click_summary)
        layout.addWidget(self.summary, 1)
        self.table = DataTable(
            ["订单号", "条码", "商品编码", "挂起原因", "批次号 / 说明", "记录时间"],
            (18, 12, 32, 8, 22, 8), (175, 120, 220, 88, 214, 90), compact=True)
        layout.addWidget(self.table, 1)
        self.pager = QWidget()
        pages = QHBoxLayout(self.pager)
        pages.setContentsMargins(0, 0, 0, 0)
        pages.addStretch()
        self.previous = QPushButton("上一页")
        self.next_page = QPushButton("下一页")
        self.page_info = QLabel()
        self.previous.clicked.connect(lambda: self.move_page(-1))
        self.next_page.clicked.connect(lambda: self.move_page(1))
        for control in (self.previous, self.page_info, self.next_page):
            pages.addWidget(control)
        layout.addWidget(self.pager)
        self.batch_table = BatchTable(
            ["合批次时间", "批次号", "审核方案", "类别", "单多件", "套图/总数", "来源", "拉图进度"],
            (10, 12, 12, 21, 8, 11, 12, 14), (95, 102, 104, 148, 72, 100, 102, 124))
        layout.addWidget(self.batch_table, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.check_refresh()
        self.timer.start(4000)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def data_version(self):
        db = self.store.db
        return (str(datetime.now().date()), db.total_changes,
                db.execute("pragma data_version").fetchone()[0], self.factory, self.batch_notice)

    def check_refresh(self):
        if self.version != self.data_version():
            self.reload()

    def change_mode(self):
        self.group = None
        self.page = 0
        self.metrics.button(0).setChecked(True)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.reload()

    def reload(self):
        if self.version and self.version[0] != str(datetime.now().date()):
            self.feedback.clear()
            self.group = None
            self.page = 0
        self.version = self.data_version()
        day = self.version[0]
        simulate = self.mode.currentIndex() == 1
        batches = self.mode.currentIndex() == 2
        self.batch_sync.setVisible(not simulate)
        self.pull.setVisible(batches)
        self.batch_table.setVisible(batches)
        self.search.setPlaceholderText("查批次号、审核方案、类别、单多件或来源" if batches else "查订单号、条码、商品编码、材质或批次号")
        self.copy.setText("复制筛选批次号" if batches else "复制筛选订单号")
        self.feedback.setVisible(not simulate and not batches and bool(self.feedback.text()))
        self.title.setText(day + "   当天建批总览")
        if batches:
            snapshot, self.rows = self.store.batch_overview(day, self.factory)
            self.erp_batches = {r["no"]: r for r in (snapshot or {}).get("rows", [])}
            self.pull_counts = self.store.get(f"pull:{day}:{self.factory or (snapshot or {}).get('factory')}", {})
            self.labels = ["今日已建批", "本机自动建批", "其他来源"]
            for i in range(6):
                button = self.metrics.button(i)
                button.setVisible(i < 3)
                if i < 3:
                    part = [r for r in self.rows if not i or r[1] == self.labels[i]]
                    count = batch_count(part) if snapshot or part else "未同步"
                    button.setText(self.labels[i] + "\n" + count)
            hint = (f"ERP 最近同步 {snapshot['checked']}。" if snapshot else "")
            hint += self.batch_notice or "总览每 10 分钟同步。开启自动拉图后每分钟同步，每批扫码前单独复核。"
            pending = sum(r[3] is None for r in self.rows)
            if pending:
                hint += f" {pending} 批套图进度待 ERP 同步。"
            if any("category" not in x for x in (snapshot or {}).get("rows", [])):
                hint += "旧快照缺少明细，请重新同步批次管理。"
            elif snapshot and snapshot["rows"]:
                missing = [label for i, label in enumerate(("审核方案", "类别", "单多件"), 4)
                           if not any(r[i] for r in self.rows)]
                if missing:
                    hint += "未读到" + "、".join(missing) + "，请检查方果列表设置后重新同步。"
            self.hint.setText(hint)
            self.render()
            return
        self.rows = self.store.overview(day, simulate)
        self.labels = ["今日累计", "已模拟" if simulate else "已核实", "未入批", "异常或暂缓", "待核实", "ERP 已建批"]
        counts = Counter(row[1] for row in self.rows)
        for i, label in enumerate(self.labels):
            button = self.metrics.button(i)
            button.setVisible(not (simulate and i >= 4))
            number = counts[label] if i else len(self.rows)
            button.setText(f"{label}\n{number:,} 张")
        self.hint.setToolTip("本机今日查询和记录按工厂、条码去重。"
                             + ("模拟未提交，旧版无工厂信息的记录单列。" if simulate else
                                "已核实含本机补录。ERP 已建批仅指历史同步匹配的其他条码，不能据此认定操作人。"))
        self.render()

    def show_summary(self):
        self.group = None
        self.reset_page()

    def click_summary(self, row, column):
        if column == 6:
            self.open_group(row)

    def open_group(self, row):
        self.group = self.keys[row]
        self.reset_page()

    def reset_page(self):
        self.page = 0
        self.render()
        self.table.scrollToTop()

    def move_page(self, delta):
        if self.group is None:
            return
        self.page += delta
        self.counter.setText(self.detail_count)
        self.render_page()
        self.table.scrollToTop()

    def render(self):
        i = self.metrics.checkedId()
        text = self.search.text().strip().lower()
        items = [r for r in self.rows if (not i or r[1] == self.labels[i])
                 and (self.group is None or group_key(r) == self.group)
                 and (not text or any(text in str(value).lower() for value in r))]
        batches = self.mode.currentIndex() == 2
        detail = self.group is not None
        self.back.setVisible(detail)
        self.summary.setVisible(not batches and not detail)
        self.table.setVisible(detail)
        self.pager.hide()
        self.detail_rows = items if detail else []
        self.orders = list(dict.fromkeys(str(r[2]) for r in items))
        self.copy.setEnabled(bool(items))
        self.counter.setText(f"{len(self.orders):,} 单 · {len(items):,} 张" if items else "暂无匹配记录")
        if batches:
            self.hint.setToolTip("")
            if items:
                self.counter.setText(batch_count(items))
            self.fill(self.batch_table, [
                (time, no, scheme, category, kind, f"{qty[0]}/{qty[1]}" if qty else "待同步", source,
                 self.pull_counts.get(no) or pull_label(scheme, qty, self.erp_batches.get(no, {})))
                for time, source, no, qty, scheme, category, kind in items])
        elif detail:
            factory, status, material = self.group
            self.hint.setText(f"{status}  /  {material or '未知材质'}  /  工厂 {factory or '未知'}    ·    搜索和复制覆盖本组所有页")
            self.detail_count = self.counter.text()
            self.render_page()
        else:
            groups = summarize(items)
            self.keys = [key for key, rows in groups]
            self.hint.setText(f"共 {len(groups)} 组，按状态、材质和工厂汇总。各组单数独立去重，同一订单可能跨组。")
            self.fill(self.summary, [
                (status, material, f"{len({r[2] for r in rows}):,}", f"{len(rows):,}",
                 factory, rows[0][0], "查看明细")
                for (factory, status, material), rows in groups])

    def render_page(self):
        items = self.detail_rows
        last = max(0, (len(items) - 1) // PAGE_SIZE)
        self.page = max(0, min(self.page, last))
        self.previous.setEnabled(self.page > 0)
        self.next_page.setEnabled(self.page < last)
        self.page_info.setText(f"第 {self.page + 1} / {last + 1} 页")
        self.pager.setVisible(last > 0)
        start = self.page * PAGE_SIZE
        self.fill(self.table, [(r[2], r[3], r[8], r[5], r[7], r[0])
                               for r in items[start:start + PAGE_SIZE]])

    @staticmethod
    def fill(table, items):
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(items))
            for n, values in enumerate(items):
                for j, value in enumerate(values):
                    table.setItem(n, j, cell(str(value) if value or value == 0 else "—"))
            if table.wordWrap():
                table.resizeRowsToContents()
        finally:
            table.setUpdatesEnabled(True)

    def copy_orders(self):
        QApplication.clipboard().setText("\n".join(self.orders))
        unit = "批次号" if self.mode.currentIndex() == 2 else "订单号"
        self.counter.setText(f"已复制 {len(self.orders)} 个{unit}")
