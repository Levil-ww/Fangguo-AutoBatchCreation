from datetime import datetime
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)
from ui_tables import DataTable, cell


class DayOverview(QWidget):
    """本机当日条码台账，查看与复制不发起 ERP 操作。"""
    sync_requested = Signal()

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.rows = []
        self.version = None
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
        self.batch_sync = QPushButton("同步批次管理")
        self.batch_sync.setToolTip("从方果 ERP 批次管理读取今日批次，无需 API Key")
        bar.addWidget(self.batch_sync)
        self.sync = QPushButton("核对 ERP 已审单")
        self.sync.setToolTip("只读匹配本厂今日订单和条码，不会解除待核实锁定")
        self.sync.clicked.connect(self.sync_requested.emit)
        bar.addWidget(self.sync)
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
        self.metrics.idClicked.connect(self.render)
        layout.addLayout(cards)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#506780")
        layout.addWidget(self.hint)
        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("查订单号、条码、材质或批次号")
        self.search.textChanged.connect(self.render)
        tools.addWidget(self.search, 1)
        self.counter = QLabel()
        tools.addWidget(self.counter)
        self.copy = QPushButton("复制筛选订单号")
        self.copy.clicked.connect(self.copy_orders)
        tools.addWidget(self.copy)
        layout.addLayout(tools)
        self.table = DataTable(
            ["记录时间", "状态", "订单号", "条码", "材质", "挂起原因", "工厂", "批次号 / 说明"],
            (10, 11, 17, 15, 12, 9, 8, 18), (84, 98, 132, 108, 98, 84, 68, 136), compact=True)
        layout.addWidget(self.table, 1)
        self.batch_table = DataTable(
            ["合批次时间", "来源", "批次号", "面单总数", "工厂"],
            (20, 22, 24, 16, 18), (110, 130, 130, 90, 80), compact=True)
        layout.addWidget(self.batch_table, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.reload()
        self.timer.start(4000)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def data_version(self):
        db = self.store.db
        return str(datetime.now().date()), db.total_changes, db.execute("pragma data_version").fetchone()[0]

    def check_refresh(self):
        if self.version != self.data_version():
            self.reload()

    def change_mode(self):
        self.metrics.button(0).setChecked(True)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.reload()

    def reload(self):
        if self.version and self.version[0] != str(datetime.now().date()):
            self.feedback.clear()
        self.version = self.data_version()
        day = self.version[0]
        simulate = self.mode.currentIndex() == 1
        batches = self.mode.currentIndex() == 2
        self.sync.setVisible(not simulate and not batches)
        self.batch_sync.setVisible(not simulate)
        self.table.setVisible(not batches)
        self.batch_table.setVisible(batches)
        self.search.setPlaceholderText("查批次号或来源" if batches else "查订单号、条码、材质或批次号")
        self.copy.setText("复制筛选批次号" if batches else "复制筛选订单号")
        self.feedback.setVisible(not simulate and bool(self.feedback.text()))
        self.title.setText(day + "   当天建批总览")
        if batches:
            snapshot, self.rows = self.store.batch_overview(day)
            self.labels = ["ERP 今日已建批", "本机自动建批", "其他来源"]
            for i in range(6):
                button = self.metrics.button(i)
                button.setVisible(i < 3)
                if i < 3:
                    part = [r for r in self.rows if not i or r[1] == self.labels[i]]
                    count = f"{len(part):,} 批 · {sum(r[3] for r in part):,} 张面单" if snapshot else "未同步"
                    button.setText(self.labels[i] + "\n" + count)
            self.hint.setText((f"工厂 {snapshot['factory']} · {snapshot['checked']} 快照。" if snapshot else "")
                              + "仅统计批次管理当前筛选结果，张数取打印面单分母。其他来源含本机无法确认的批次。"
                              "未入批请看「真实建批」中的本机记录。")
            self.render()
            return
        self.rows = self.store.overview(day, simulate)
        self.labels = ["今日累计", "已模拟" if simulate else "已核实", "未入批", "异常或暂缓", "待核实", "ERP 已建批"]
        for i, label in enumerate(self.labels):
            button = self.metrics.button(i)
            button.setVisible(not (simulate and i >= 4))
            number = sum(1 for row in self.rows if i == 0 or row[1] == label)
            button.setText(f"{label}\n{number:,} 张")
        self.hint.setText("点击上方数字筛选明细。本机今日查询和记录按工厂、条码去重。"
                          + ("模拟未提交，旧版无工厂信息的记录单列。" if simulate else
                             "已核实含本机补录。ERP 已建批仅指接口匹配的其他条码，不能据此认定操作人。"))
        self.render()

    def render(self):
        i = self.metrics.checkedId()
        text = self.search.text().strip().lower()
        items = [r for r in self.rows if (not i or r[1] == self.labels[i])
                 and (not text or any(text in str(value).lower() for value in r))]
        self.orders = list(dict.fromkeys(str(r[2]) for r in items))
        batches = self.mode.currentIndex() == 2
        table = self.batch_table if batches else self.table
        self.copy.setEnabled(bool(items))
        self.counter.setText(f"{len(self.orders):,} 单 · {len(items):,} 张" if items else "暂无匹配记录")
        if batches and items:
            self.counter.setText(f"{len(items):,} 批 · {sum(r[3] for r in items):,} 张面单")
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(items))
            for n, values in enumerate(items):
                for j, value in enumerate(values):
                    table.setItem(n, j, cell(str(value) if value or value == 0 else "—"))
        finally:
            table.setUpdatesEnabled(True)

    def copy_orders(self):
        QApplication.clipboard().setText("\n".join(self.orders))
        unit = "批次号" if self.mode.currentIndex() == 2 else "订单号"
        self.counter.setText(f"已复制 {len(self.orders)} 个{unit}")
