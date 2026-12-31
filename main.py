import sys, os, re
from pathlib import Path
from PySide6.QtWidgets import *
from PySide6.QtCore import Qt, QTimer, QTime, QLockFile
from engine import *
from app_version import VERSION
from overview import DayOverview
from image_pull import remember_printed
from pull_queue import PullQueue
from worker import Worker, select_batches
from ui_tables import DataTable, cell, QuantityDelegate, StatusDelegate, status_colors
from daily_plan import DailyPlan, defaults, resolve, timing, condition, GROUPS
from plan_dialog import PlanDialog, edit_morning, rule_details
from rule_picker import ChoiceButton, ReasonPicker, RuleSync
from PySide6.QtCore import QUrl
from embedded import Browser, URL
from PySide6.QtGui import QColor, QIcon


def is_today_range(scope, day):
    return bool(scope and scope[1] == (day+" 00:00:00", day+" 23:59:59"))


def button(title, fn, primary=False):
    b = QPushButton(title)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(lambda: fn())
    return b


def combo(values):
    c = QComboBox()
    c.addItems(values)
    return c


def spin(v, hi=99999):
    s = QSpinBox()
    s.setRange(1, hi)
    s.setValue(v)
    return s


def row(layout, *controls):
    line = QHBoxLayout()
    for c in controls:
        if isinstance(c, str):
            c = QLabel(c)
        if c is None:
            line.addStretch()
        else:
            line.addWidget(c)
    layout.addLayout(line)


def fill(t, data):
    t.setRowCount(len(data))
    for i, values in enumerate(data):
        for j, v in enumerate(values):
            t.setItem(i, j, cell(v))


def clean(s):
    return ",".join(
        dict.fromkeys(filter(None, [v.strip() for v in re.split("[,，、]", s)]))
    )


def confirm(parent, title, desc, *, info=None):
    m = QMessageBox(parent)
    m.setWindowTitle(title)
    m.setTextFormat(Qt.PlainText)
    m.setText(desc.split("\n")[0])
    if info:
        m.setInformativeText(info)
    if "\n" in desc:
        m.setDetailedText(desc)
    m.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    m.setDefaultButton(QMessageBox.No)
    return m.exec() == QMessageBox.Yes


class Window(QWidget):
    def __init__(self, root):
        super().__init__()
        self.setWindowTitle(f"方果自动建批  ·  工厂端    {VERSION}  内置版")
        self.resize(1170, 825)
        self.store = Store(root / "jobs.db")
        saved = self.store.get("followup_rules", None)
        if saved is None:
            legacy = self.store.get("rules", None)
            source = ([Rule(**d) for d in legacy] if legacy is not None else
                      [Rule(reason=k, materials=m) for m in ("吸水皮革", "双面格,防辣椒油")
                       for k in ("单件", "多件")] + [Rule(reason="成品", minimum=1)] +
                      [Rule(reason=k, materials=",".join(MIXED_MATERIALS), minimum=1)
                       for k in ("单件", "多件")])
            self.rules = followup_rules(source)
            for r in source:
                if not r.enabled:
                    self.rules.extend(replace(x, enabled=False) for x in followup_rules([replace(r, enabled=True)]))
        else:
            self.rules = [Rule(**d) for d in saved]
        if not self.store.get("mixed_materials_v1", False):
            self.rules = upgrade_mixed_rules(self.rules)
            self.store.put("followup_rules", list(map(asdict, self.rules)))
            self.store.put("mixed_materials_v1", True)
        saved_morning = self.store.get("morning_rules", None)
        self.morning = morning_rules() if saved_morning is None else [Rule(**d) for d in saved_morning]
        self.tasks = self.store.get("daily_tasks", defaults())
        if not self.store.get("morning_window_v1", False):
            for task in self.tasks:
                if task["id"] == "morning" and task["group"] == 0 and task["kind"] == 1:
                    task.update(kind=3, carry=False)
                    self.store.put("daily_tasks", self.tasks)
            self.store.put("morning_window_v1", True)
        self.daily = None
        self.active_task = None
        self.busy = False
        self.schedule = None
        self.bound_scope = None
        self.worker = Worker(root)
        self.worker.message.connect(self.log)
        self.worker.done.connect(self.done)
        self.worker.ask.connect(self.ask)
        self.worker.review_plan.connect(self.review_plan)
        self.worker.recovery_done.connect(self.recovered)
        self.worker.quantities.connect(self.choose_counts)
        self.webstate = QLabel("正在检查登录状态")
        self.worker.session.connect(self.set_session)
        self.worker.check_state.connect(self.show_check)
        self.worker.paused_at_checkpoint.connect(self.show_paused)
        self.root = root
        self.browser = None
        box = QVBoxLayout(self)
        box.setContentsMargins(26, 22, 26, 24)
        box.setSpacing(16)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(32, 32))
        title = QLabel("方果  ·  自动建批")
        title.setObjectName("title")
        self.state = QLabel()
        self.state.hide()
        self.state.linkActivated.connect(lambda _: self.tabs.setCurrentWidget(self.pages["详细日志"]))
        self.running_text = ""
        row(box, logo, title, None, self.webstate, self.state)
        self.tabs = tabs = QTabWidget()
        box.addWidget(tabs)

        self.pages = {}

        def tab(name, w):
            tabs.addTab(w, name)
            self.pages[name] = w
            return w

        def page(name):
            w = tab(name, QWidget())
            l = QVBoxLayout(w)
            l.setContentsMargins(16, 16, 16, 16)
            l.setSpacing(14)
            return l

        home = page("运行控制")
        home.setSpacing(6)
        home.setContentsMargins(16, 8, 16, 8)
        self.scope_label = QLabel("请在软件内登录方果，推单日期默认今天全天")
        self.scope_label.setStyleSheet("color:#124e8d;font-weight:bold")
        self.worker.display.connect(self.scope_label.setText)

        self.mode = combo(["模拟运行", "半自动 · 逐批确认", "全自动 · 直接提交"])
        self.trigger = combo(["手动执行", "间隔循环", "定时执行"])
        self.interval = spin(self.store.get("interval", 5), 1440)
        self.urgent = spin(self.store.get("urgent", 60), 1440)
        self.build_settings(home)
        self.manual_quantity = QCheckBox("手动选量（忽略最低张数）")
        self.manual_quantity.setToolTip("默认按正式规则模拟。勾选后仅在非早班手动模拟时自选数量。")
        self.plan_check = QCheckBox("先调整建批计划")
        self.plan_check.setToolTip("按正式规则生成计划，可调整每批张数上限及执行顺序，之后逐批确认。")
        self.extra_preview = False
        self.pause_button = button("暂停", self.pause)
        self.stop_button = button("停止全部任务", self.stop)
        self.execute_button = button("", self.begin, True)
        self.trigger.currentIndexChanged.connect(self.update_execute_button)
        self.mode.currentIndexChanged.connect(self.update_execute_button)
        self.update_execute_button()
        row(
            home,
            self.execute_button,
            self.manual_quantity,
            self.plan_check,
            self.pause_button,
            self.stop_button,
            None,
            button("使用示例数据预览", lambda: self.start("demo")),
        )
        self.daily_info = QLabel()
        self.daily_info.setStyleSheet("color:#176458;font-weight:bold")
        self.daily_info.setWordWrap(True)
        self.daily_info.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        row(home, self.daily_info, button("查看去向", self.open_today),
            button("处理异常", self.open_issues))
        self.stats = QLabel()
        self.caption = QLabel("本轮查询结果")
        self.caption.setStyleSheet("font-size:16px;font-weight:bold")
        self.layout_status = QLabel()
        self.layout_status.setStyleSheet("color:#08755d")
        self.layout_path = []
        self.worker.layout_verified.connect(self.show_layout)
        row(home, self.caption, self.layout_status, None, self.stats, button("复制表格", self.copy_results))
        self.results = DataTable(
            ["规则", "计划订单数", "查询张数", "计划张数", "执行状态"],
            (38, 15, 12, 12, 23), (230, 116, 98, 98, 174),
        )
        for col in (1, 2, 3):
            self.results.setItemDelegateForColumn(col, QuantityDelegate(self.results))
        self.results.setItemDelegateForColumn(4, StatusDelegate(self.results))
        self.results.setMinimumHeight(158)
        home.addWidget(self.results, 1)
        self.summary = QLabel(
            "每个不同条码计 1 张。沿用内置页日期，模拟运行不提交审核。"
        )
        self.summary.setWordWrap(True)
        home.addWidget(self.summary)
        self.note = QPlainTextEdit()
        self.note.setReadOnly(True)
        self.note.setMinimumHeight(44)
        self.note.setMaximumHeight(68)
        self.note.setPlaceholderText("点击结果行查看查询总数、暂缓和缺件原因")
        home.addWidget(self.note)
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.worker.actual_rule.connect(self.show_actual_rule)
        self.worker.result.connect(self.query_result)
        self.worker.finished_rows.connect(self.show_finished_rows)
        self.worker.summary.connect(self.summary.setText)
        self.action = None
        self.reset_results("待执行")
        self.overview = DayOverview(self.store)
        self.pulls = PullQueue(self)
        self.batch_running = False
        self.batch_last = datetime.min
        self.overview.mode.setCurrentIndex(2)
        self.overview.batch_sync.clicked.connect(lambda: self.sync_batch_list(True))
        self.overview.mode.currentIndexChanged.connect(lambda _: self.sync_batch_list())
        self.factory = page("方果 ERP")
        self.keep_today = QCheckBox("推单日期保持今天全天")
        self.keep_today.setChecked(True)
        row(
            self.factory,
            self.keep_today,
            "空闲时自动校正。查历史订单请先取消勾选。",
            None,
            button("返回订单审核", self.return_review),
            button("运行控制", lambda: tabs.setCurrentWidget(self.pages["运行控制"]), True),
        )
        self.worker.web_request.connect(self.request_web)
        tabs.currentChanged.connect(self.on_tab)
        self.worker.start()
        rl = page("建批规则")
        row(
            rl,
            button("早班规则…", lambda: edit_morning(self)),
            button("独立批规则…", self.manage_splits),
            QLabel("后续规则"),
            *[
                button(x, lambda a=x: self.edit(a), x == "新增")
                for x in ["新增", "修改", "复制", "启停", "上移", "下移", "删除"]
            ],
            None,
        )
        self.rt = DataTable(
            [
                "状态",
                "挂起原因",
                "材质",
                "排版",
                "目标张数",
                "最低张数",
                "尾单截止",
                "越界处理",
            ],
            (8, 14, 26, 11, 10, 10, 10, 11),
            (66, 98, 146, 90, 88, 88, 88, 90),
        )
        self.rt.cellDoubleClicked.connect(lambda *_: self.edit("修改"))
        rl.addWidget(self.rt)
        rl.addWidget(
            QLabel(
                "后续规则按顺序去重。镜面皮革、镜面皮革卷材、pu防水归 PU 组，单多件合批，参数沿用首条启用的 PU 规则。成品按材质分组。"
            )
        )
        hl = page("建批记录")
        self.day = QComboBox()
        self.day.currentIndexChanged.connect(lambda _: self.history())
        row(
            hl,
            "日期",
            self.day,
            button("刷新", self.history),
            button("查看明细", self.detail),
            QLabel(f"保留近 {Store.HISTORY_DAYS} 天，待核实及待解锁除外"),
            None,
            button("核实已创建", lambda: self.resolve(True)),
            button("确认未创建并解除锁定", lambda: self.resolve(False)),
        )
        self.issues_only = QCheckBox("仅看需核查记录")
        self.issues_only.toggled.connect(lambda _: self.history())
        row(hl, self.issues_only, "列表未见不代表已解散。请先在 ERP 核实，再选择记录处理。", None,
            button("工厂端复核 / 解散解锁", self.recover))
        self.ht = DataTable(
            ["编号", "时间", "状态", "批次号", "方案", "类别", "挂起原因", "张数"],
            (45, 110, 50, 90, 55, 130, 90, 45),
            (60, 172, 70, 88, 80, 90, 80, 58), compact=True,
        )
        self.ht.cellDoubleClicked.connect(lambda *_: self.detail())
        hl.addWidget(self.ht)
        tab("当天建批总览", self.overview)
        logs = page("详细日志")
        row(
            logs,
            "运行过程与异常详情",
            None,
            button(
                "复制日志",
                lambda: QApplication.clipboard().setText(self.console.toPlainText()),
            ),
        )
        logs.addWidget(self.console)
        self.results.cellClicked.connect(
            lambda i, j: self.note.setPlainText(self.results.item(i, 4).toolTip())
        )
        self.refresh()
        self.history()
        if self.store.pending():
            self.log("有待核实批次，请先到记录页处理。")
        self.log(
            "登录后默认选择今天全天。请核对推单日期，确认订单已同步到工厂，再执行或启动调度。"
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.timeout.connect(self.sync_batch_list)
        self.timer.start(1000)

    def build_settings(self, home):
        panel = QFrame()
        panel.setObjectName("settings")
        panel.setStyleSheet("""
            QFrame#settings {background:white;border:1px solid #d6e2ef;border-radius:10px}
            QLabel {background:transparent;color:#415670}
            QLabel#section {color:#174b87;font-weight:bold}
            QLabel#hint {color:#546a84}
            QPushButton {background:#f4f8ff;color:#16559e;padding:6px 12px}
            QLineEdit,QSpinBox,QComboBox {padding:6px 10px}
            QComboBox::drop-down {border:none;width:24px}
            QSpinBox::up-button,QSpinBox::down-button {border:none;width:20px;margin:1px;background:#edf4fc}
            QLineEdit:focus,QSpinBox:focus,QComboBox:focus {border-color:#2871d1}
        """)
        home.addWidget(panel)
        grid = QGridLayout(panel)
        grid.setContentsMargins(16, 10, 16, 12)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self.scope_label, 0, 0, 1, 2)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(button("只读测试", lambda: self.start("test")))
        actions.addWidget(button("1  登录 / 核对工厂和日期", self.open_factory))
        grid.addLayout(actions, 0, 2)
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background:#e3ebf5")
        grid.addWidget(divider, 1, 0, 1, 3)

        def section(index, title, *fields):
            label = QLabel(title)
            label.setObjectName("section")
            grid.addWidget(label, index, 0)
            line = QHBoxLayout()
            line.setSpacing(10)
            for field in fields:
                line.addWidget(QLabel(field) if isinstance(field, str) else field)
            line.addStretch()
            grid.addLayout(line, index, 1, 1, 2)

        # Qt drops native arrows when the subcontrols have custom borders.
        for field in (self.mode, self.trigger, self.urgent, self.interval):
            icons = QVBoxLayout(field)
            icons.setContentsMargins(0, 1, 1, 1)
            icons.setSpacing(0)
            for mark in ("▾",) if isinstance(field, QComboBox) else ("+", "−"):
                icon = QLabel(mark)
                icon.setFixedWidth(21)
                icon.setAlignment(Qt.AlignCenter)
                icon.setAttribute(Qt.WA_TransparentForMouseEvents)
                icon.setStyleSheet("font: bold 12px 'Segoe UI';color:#39669b")
                icons.addWidget(icon, 1, Qt.AlignRight)

        self.urgent.setSuffix(" 分钟")
        self.interval.setSuffix(" 分钟")
        mode_hint = QLabel()
        mode_hint.setObjectName("hint")
        def describe_mode(index):
            mode_hint.setText(("只预览结果，不提交审核", "核对订单后，点「确认建批」才会提交", "启动后自动提交，不再逐批询问")[index])
            mode_hint.setStyleSheet("color:#b54708" if index else "color:#08755d")

        self.mode.currentIndexChanged.connect(describe_mode)
        describe_mode(self.mode.currentIndex())
        selector_width = max(self.mode.sizeHint().width(), self.trigger.sizeHint().width()) + 28
        self.mode.setFixedWidth(selector_width)
        self.trigger.setFixedWidth(selector_width)
        section(2, "2  如何提交", self.mode, "急单阈值", self.urgent, mode_hint)
        self.urgent.setToolTip("距截止时间不足设定分钟数的订单优先处理")
        hint = QLabel()
        hint.setObjectName("hint")
        self.plan_button = button("编辑定时计划", self.edit_plan)
        self.today = QLabel()
        self.today.setObjectName("hint")
        self.today.setMaximumWidth(480)

        def describe_trigger(index):
            self.plan_button.setVisible(index == 2 or bool(self.schedule))
            self.interval.setVisible(index == 1)
            self.today.setVisible(index == 2)
            hint.setVisible(index != 2)
            hint.setText("确认店铺订单已同步到工厂后，再执行一次" if not index else "立即执行首轮，每轮结束后等待所选时间再执行")
            self.update_today()

        self.trigger.currentIndexChanged.connect(describe_trigger)
        self.mode.currentIndexChanged.connect(self.update_today)
        section(3, "3  何时执行", self.trigger, self.interval, self.plan_button, hint, self.today)
        describe_trigger(self.trigger.currentIndex())

    def plan_view(self):
        return self.daily or DailyPlan(self.store, self.tasks,
            (self.mode.currentIndex(), self.worker.factory_id))

    def edit_plan(self):
        if self.busy and not self.schedule:
            return self.log("请先等待当前任务结束。")
        d = PlanDialog(self, self.plan_view(), bool(self.schedule))
        if d.exec():
            self.tasks = d.tasks
            self.store.put("daily_tasks", self.tasks)
            self.trigger.setCurrentIndex(2)
            self.update_today()

    def update_today(self):
        if self.trigger.currentIndex() != 2:
            return
        plan = self.plan_view()
        now = datetime.now()
        if plan.day is None or not self.active_task:
            plan.refresh(now)
        pending = [t for t in plan.tasks if t["id"] not in plan.records and
                   plan.status(t, now) != "已过时段"]
        done = sum("已完成" in plan.records.get(t["id"], "") for t in plan.tasks)
        info = f"今日 {len(plan.tasks)} 项 · 完成 {done} · 待执行 {len(pending)}"
        if self.active_task:
            info += " · 正在执行 " + self.active_task[1]["name"]
        elif pending:
            t = pending[0]
            status = plan.status(t, now)
            info += " · 下一项 " + (t["start"] if status == "等待执行" else status) + " " + t["name"]
        if self.daily and not self.active_task and not self.busy and not self.worker.pause.is_set():
            waiting = "等待执行"
            if pending:
                waiting += " · " + ("下次 " + t["start"] if status == "等待执行" else status)
            self.show_status(waiting, "#087651")
        self.today.setToolTip(info)
        self.today.setText(self.today.fontMetrics().elidedText(info, Qt.ElideRight, 470))

    def show_layout(self, before, after):
        if not self.layout_path:
            self.layout_path.append(before)
        if self.layout_path[-1] != after or before != after:
            self.layout_path.append(after)
        path = " → ".join(self.layout_path)
        self.layout_status.setToolTip(path)
        self.layout_status.setText("排版已核实 · " + self.layout_status.fontMetrics().elidedText(
            path, Qt.ElideLeft, 260))

    def reset_results(self, label, rules=None):
        self.layout_path.clear()
        self.layout_status.clear()
        self.layout_status.setToolTip("")
        self.caption.setText(label)
        self.names = []
        self.row_ranges = []
        for r in (self.rules if rules is None else rules):
            if not r.enabled:
                continue
            labels = (["成品 · " + "、".join(group) for group in FINISHED_GROUPS]
                      if r.grouped_finished else [r.label])
            self.row_ranges.append(range(len(self.names), len(self.names) + len(labels)))
            self.names.extend(labels)
        self.stats.setText(f"本轮 {len(self.row_ranges)} 条规则 · 跟随网页日期")
        self.results.clearSelection()
        self.results.setRowCount(len(self.names))
        for i in range(len(self.names)):
            self.set_result(i, None, "待查询", "")
        self.note.setPlainText("查询张数包含暂缓和未入批的明细，同组分批只在首行计数。“—”表示尚未获取。点击行查看查询结果和未入批原因。")

    def query_result(self, index, counts, status, detail):
        for row in self.row_ranges[index]:
            self.set_result(row, counts, status, detail)

    def show_finished_rows(self, index, entries):
        # 独立批在查询完成后才确定，没有预建的表格行。
        while index >= len(self.row_ranges):
            self.row_ranges.append(range(len(self.names), len(self.names)))
        span = self.row_ranges[index]
        delta = len(entries) - len(span)
        for _ in range(max(0, delta)):
            self.results.insertRow(span.stop)
        for _ in range(max(0, -delta)):
            self.results.removeRow(span.start)
        self.names[span.start:span.stop] = [entry[0] for entry in entries]
        self.row_ranges[index] = range(span.start, span.stop + delta)
        for j in range(index + 1, len(self.row_ranges)):
            old = self.row_ranges[j]
            self.row_ranges[j] = range(old.start + delta, old.stop + delta)
        for row, (_, counts, status, detail) in zip(self.row_ranges[index], entries):
            self.set_result(row, counts, status, detail)

    def show_actual_rule(self, i, label):
        i = self.row_ranges[i].start
        self.names[i] = label
        self.results.item(i, 0).setText(label)
        self.results.item(i, 0).setToolTip(label)

    def set_result(self, i, counts, status, detail):
        orders, planned = counts[:2] if counts else (None, None)
        queried = counts[2] if counts and len(counts) == 3 else None
        if status == "无匹配订单":
            queried = 0
        values = [self.names[i], orders, queried, planned, status]
        for j, v in enumerate(values):
            if v is None:
                v = "未获取"
            tooltip = None
            if j == 4:
                tooltip = detail or status
            elif counts is None and detail:
                tooltip = f"{self.names[i]}\n{status} · {detail}"
            item = cell(v, tooltip)
            if j == 4:
                item.setForeground(QColor(status_colors(status)[0]))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            elif v == "未获取":
                item.setForeground(QColor("#71839a"))
            self.results.setItem(i, j, item)
        if self.results.item(i, 4).isSelected():
            self.note.setPlainText(detail or status)

    def copy_results(self):
        columns = range(self.results.columnCount())
        lines = [[self.results.horizontalHeaderItem(j).text() for j in columns]]
        for i in range(self.results.rowCount()):
            lines.append([self.results.item(i, j).text() for j in columns])
        QApplication.clipboard().setText(
            "\n".join("\t".join(" ".join(c.split()) for c in line) for line in lines)
        )
        self.note.setPlainText(f"已复制 {len(lines)-1} 条规则及表头，可直接粘贴到 Excel。")

    def on_tab(self, i):
        if self.tabs.widget(i) is self.overview:
            if self.browser and not self.busy and not self.schedule:
                self.browser.return_from_batches()
            self.sync_batch_list()
        if self.tabs.widget(i) is self.pages["方果 ERP"] and self.browser is None:
            self.browser = Browser(self.root, self)
            self.browser.stop_requested = self.worker.stop.is_set
            self.browser.can_commit = lambda: not (self.worker.stop.is_set() or self.worker.pause.is_set()
                                                    or self.worker.closing.is_set())
            self.factory.addWidget(self.browser, 1)
            self.browser.setUrl(QUrl(URL))

    def open_factory(self):
        self.tabs.setCurrentWidget(self.pages["方果 ERP"])

    def return_review(self):
        if self.busy:
            return
        if self.browser and self.browser.url().path() != QUrl(URL).path():
            self.browser.setUrl(QUrl(URL))
        elif self.browser and not self.browser.loaded:
            self.browser.reload()

    def manage_splits(self):
        if self.busy or self.schedule:
            return QMessageBox.information(self, "建批规则", "请在本轮结束并停止调度后修改。")
        specs = independent_rules(self.store)
        dialog = QDialog(self)
        dialog.setWindowTitle("独立批规则")
        dialog.resize(980, 480)
        layout = QVBoxLayout(dialog)
        table = DataTable(["优先级", "状态", "规则名称", "生产材质", "店铺", "编码含任一词"],
                          (8, 9, 19, 14, 26, 24), (75, 65, 136, 104, 170, 146))
        def refresh(i):
            fill(table, [(n, "启用" if s["enabled"] else "停用", s["name"], s["material"],
                          s["shops"] or "全部店铺", s["words"] or "不限编码")
                         for n, s in enumerate(specs, 1)])
            if specs:
                table.selectRow(max(0, min(i, len(specs)-1)))
        def change(action):
            i = table.currentRow()
            if i < 0 and action != "新增":
                return
            if action in ("新增", "修改", "复制"):
                spec = dict(name="", material="", shops="", words="", enabled=True) if action == "新增" else specs[i].copy()
                if action == "复制":
                    spec.update(name=spec["name"] + " 副本", enabled=False)
                if not self.edit_split(dialog, spec, [s["name"] for j,s in enumerate(specs)
                                                      if action != "修改" or j != i]):
                    return
                if action == "修改":
                    specs[i] = spec
                else:
                    i = len(specs)
                    specs.append(spec)
            elif action == "启停":
                specs[i]["enabled"] = not specs[i]["enabled"]
            elif action == "删除":
                if not confirm(dialog, "删除独立批规则", "确定删除「" + specs[i]["name"] + "」？"):
                    return
                specs.pop(i)
            else:
                j = i + (1 if action == "下移" else -1)
                if not 0 <= j < len(specs):
                    return
                specs[i], specs[j] = specs[j], specs[i]
                i = j
            self.store.put("independent_rules", specs)
            refresh(i)
        row(layout, *[button(x, lambda op=x: change(op), x=="新增")
                      for x in ("新增","修改","复制","启停","上移","下移","删除")], None)
        table.cellDoubleClicked.connect(lambda *_: change("修改"))
        layout.addWidget(table)
        layout.addWidget(QLabel("仅后续生产规则参与独立分批，早班和货架成品不参与。每个条码只进入从上到下首条命中的独立批。"))
        row(layout, "更改自动保存，复制的规则默认停用。", None, button("关闭", dialog.accept))
        refresh(0)
        dialog.exec()
        dialog.deleteLater()

    def edit_split(self, parent, settings, taken):
        from uuid import uuid4
        dialog = QDialog(parent)
        dialog.setWindowTitle("编辑独立批规则")
        dialog.setMinimumWidth(620)
        form = QFormLayout(dialog)
        title = QLineEdit(settings["name"])
        material = combo(sorted({m for r in self.rules if r.allows_splits
                                 for m in r.materials.split(",") if m}))
        material.setEditable(True)
        material.setCurrentText(settings["material"])
        form.addRow("规则名称", title)
        form.addRow("生产材质", material)
        enabled = QCheckBox("启用生产独立批，单件和多件合批，最低 1 张")
        enabled.setChecked(settings["enabled"])
        form.addRow(enabled)
        words = QLineEdit(settings["words"])
        words.setPlaceholderText("多个关键词用逗号分隔，匹配商品编码中的任意位置")
        form.addRow("编码含任一词", words)
        form.addRow(QLabel("店铺留空适用全部店铺，关键词留空适用全部编码。两项至少填一项。"))

        toolbar = QHBoxLayout()
        form.addRow(toolbar)
        search = QLineEdit()
        search.setPlaceholderText("搜索平台或店铺名")
        search.setClearButtonEnabled(True)
        toolbar.addWidget(search, 1)
        shops = QListWidget()
        shops.setMinimumHeight(180)
        shops.setSelectionMode(QAbstractItemView.NoSelection)
        shops.setStyleSheet("QListWidget::item { padding: 5px }")
        form.addRow(shops)
        note = QLabel()
        note.setWordWrap(True)
        count = QLabel()
        status = QHBoxLayout()
        status.addWidget(note, 1)
        status.addWidget(count)
        form.addRow(status)

        def items():
            return [shops.item(i) for i in range(shops.count())]

        def selected():
            return [item.text() for item in items() if item.checkState() == Qt.Checked]

        def update_count():
            count.setText(f"已选 {len(selected())} / {shops.count()} 家")

        def filter_shops():
            query = search.text().strip().casefold()
            for item in items():
                item.setHidden(query not in item.text().casefold())

        def populate(chosen):
            factory, catalog = self.worker.shop_catalog(self.store)
            available = catalog.get("shops", [])
            missing = [path for path in chosen if path not in available] if available else []
            shops.blockSignals(True)
            shops.clear()
            for path in dict.fromkeys(chosen + available):
                item = QListWidgetItem(path, shops)
                item.setToolTip(path)
                if path in missing:
                    item.setForeground(QColor("#b42318"))
                    item.setToolTip(path + " · 本地同步列表未找到，请同步后核对平台和店名")
                item.setCheckState(Qt.Checked if path in chosen else Qt.Unchecked)
            shops.blockSignals(False)
            filter_shops()
            update_count()
            note.setText(
                f"工厂 {factory} · 本地店铺更新于 {catalog['updated']}"
                + (" · 红色店铺未在同步列表中找到，请核对或重新选择" if missing else "")
                if available else "登录方果订单审核页，展开筛选区后可同步店铺。"
            )

        def supplement():
            value, ok = QInputDialog.getText(dialog, "补充店铺", "平台/店铺名，多个用逗号分隔")
            if ok and clean(value):
                search.clear()
                populate(selected() + clean(value).split(","))

        def clear_checks():
            shops.blockSignals(True)
            for item in items():
                item.setCheckState(Qt.Unchecked)
            shops.blockSignals(False)
            update_count()

        search.textChanged.connect(filter_shops)
        shops.itemChanged.connect(update_count)
        populate(list(filter(None, settings["shops"].split(","))))
        token = uuid4().hex
        def fetch():
            sync.setEnabled(False)
            note.setText("正在读取方果店铺…")
            self.worker.queue.put(("shops", token))
        def receive(key, result):
            if key != token:
                return
            sync.setEnabled(True)
            if result.get("error") or not result.get("shops"):
                note.setText(result.get("error") or "未读取到店铺，已保留本地列表。")
                return
            populate(selected())

        def save():
            name, mat = title.text().strip(), material.currentText().strip()
            values = clean(words.text())
            if not name or name in taken or not mat or clean(mat) != mat or "," in mat:
                note.setText("请填写不重复的规则名称，并选择一种生产材质。")
                return
            chosen = selected()
            if not (chosen or values) or any(not all(path.partition("/")) for path in chosen):
                note.setText("请填写平台/店铺名或至少一个编码关键词。")
                return
            settings.update(name=name, material=mat, enabled=enabled.isChecked(), shops=",".join(chosen), words=values)
            dialog.accept()
        sync = button("同步方果店铺", fetch)
        for action in (sync, button("手动补充", supplement), button("清空勾选", clear_checks)):
            action.setAutoDefault(False)
            toolbar.addWidget(action)
        form.addRow(button("保存规则", save, True))
        self.worker.options_ready.connect(receive)
        try:
            return dialog.exec()
        finally:
            self.worker.options_ready.disconnect(receive)
            dialog.deleteLater()

    def request_web(self, packet):
        if self.browser is None:
            packet[1].put({"error": "请在「方果 ERP」内登录并核对推单日期", "notClicked": True})
        else:
            cmd, answer = packet
            if (cmd["op"] == "status" and not self.busy and not self.schedule
                    and not self.bound_scope and self.keep_today.isChecked()):
                day = datetime.now().date().isoformat()
                if not is_today_range(self.observed_scope(), day) and datetime.now() >= self.browser.review_retry_at:
                    packet = (dict(cmd, op="reviewToday", day=day), answer)
            self.browser.request(packet)

    def set_session(self, s):
        label = "已登录" if "已登录" in s else "请登录方果" if s == "待登录" else s
        self.webstate.setText(label)
        self.webstate.setToolTip(s)
        self.update_today()
        color = "#087651" if "已登录" in s else "#b42318" if s == "待登录" else "#a4500b"
        self.webstate.setStyleSheet(f"font-weight:bold;color:{color};padding:6px")

    def show_check(self, message):
        if self.action == "test":
            self.summary.setText("只读测试 · " + message)

    def show_status(self, text="", color="#16559e"):
        if self.state.text() != text:
            self.state.setText(text)
            self.state.setStyleSheet(f"font-weight:bold;color:{color};padding:6px")
        self.state.setVisible(bool(text))

    def show_problem(self, text):
        self.show_status(text + ' · <a href="log" style="color:#b42318">查看原因</a>', "#b42318")

    def show_paused(self):
        if self.worker.pause.is_set():
            self.show_status("已暂停", "#a4500b")

    def show_activity(self):
        if self.worker.pause.is_set():
            if not self.busy:
                self.show_paused()
        elif self.busy:
            self.show_status(self.running_text)
        elif self.daily:
            self.update_today()
        elif self.schedule == 1:
            self.show_status("等待执行 · 下次 " + self.next.strftime("%H:%M:%S"), "#087651")
        else:
            self.show_status()

    def log(self, s):
        self.console.appendPlainText(datetime.now().strftime("%H:%M:%S") + "    " + s)

    def refresh(self):
        self.store.put("followup_rules", list(map(asdict, self.rules)))
        seen = set()
        def status(r):
            if not r.enabled:
                return "停用"
            keys = {(r.reason, m.strip()) for m in (r.materials or "成品").split(",")}
            overlap = keys & seen
            seen.update(keys)
            return "已覆盖" if overlap == keys else "部分覆盖" if overlap else "启用"

        fill(
            self.rt,
            [
                [
                    status(r),
                    reason_text(r.reason),
                    r.materials or "不限材质",
                    r.layout,
                    r.target,
                    r.minimum,
                    r.cutoff,
                    "允许超量" if r.exceed else "移至下批",
                ]
                for r in self.rules
            ],
        )

    def edit(self, action):
        if self.busy or self.schedule:
            return self.log("请先停止任务")
        i = self.rt.currentRow()
        if action != "新增" and i < 0:
            return
        r = Rule() if action == "新增" else self.rules[i]
        if action == "删除":
            if not confirm(self, "删除规则", "确认删除当前规则？"):
                return
            self.rules.pop(i)
        elif action == "启停":
            r.enabled = not r.enabled
        elif action == "复制":
            self.rules.insert(i + 1, Rule(**{**asdict(r), "enabled": False}))
            i += 1
        elif action in ("上移", "下移"):
            j = i + (1 if action == "下移" else -1)
            if not 0 <= j < len(self.rules):
                return
            self.rules[i], self.rules[j] = self.rules[j], r
            i = j
        else:
            d = QDialog(self)
            d.setWindowTitle(action + "建批规则")
            d.setMinimumWidth(560)
            f = QFormLayout(d)
            reason = ReasonPicker(r.reason)
            mat = ChoiceButton("材质", r.materials if action == "修改" else "")
            col = ChoiceButton("颜色", "")
            col.setParent(d)
            col.hide()
            target = spin(r.target)
            minimum = spin(r.minimum)
            cutoff = QTimeEdit(QTime.fromString(r.cutoff, "HH:mm"))
            cutoff.setDisplayFormat("HH:mm")
            exceed = combo(["整单移至下一批", "允许本批超量"])
            exceed.setCurrentIndex(int(r.exceed))
            for name, w in zip(
                [
                    "挂起原因",
                    "材质（多选）",
                    "目标张数",
                    "最低成批张数",
                    "尾单截止",
                    "加入整单会超量时",
                ],
                [reason, mat, target, minimum, cutoff, exceed],
            ):
                f.addRow(name, w)
            f.addRow(QLabel("单笔超过目标时单独成批，始终保持整单。"))
            save = button("保存规则", lambda: None, True)
            save.setAutoDefault(False)

            def validate():
                if not reason.currentText():
                    QMessageBox.warning(d, "规则无效", "请至少选择一个挂起原因。")
                    return
                if reason.currentText() != "成品" and not mat.current:
                    QMessageBox.warning(d, "规则无效", "生产请选择材质。")
                    return
                if minimum.value() > target.value():
                    QMessageBox.warning(d, "规则无效", "最低张数不得超过目标。")
                    return
                d.accept()

            save.clicked.connect(validate)
            sync = RuleSync(d, self.worker, reason, mat, col, save)
            f.insertRow(2, sync)

            def show_fields(value):
                production = value != "成品"
                f.setRowVisible(mat, production)
                f.setRowVisible(sync, production)

            reason.currentTextChanged.connect(show_fields)
            show_fields(reason.currentText())
            f.addRow(save)
            d.finished.connect(d.deleteLater)
            if not d.exec():
                return
            new = Rule(
                reason.currentText(),
                "" if reason.currentText() == "成品" else mat.value(),
                "",
                target.value(),
                minimum.value(),
                cutoff.time().toString("HH:mm"),
                bool(exceed.currentIndex()),
                r.enabled, node=True,
            )
            if new.minimum > new.target:
                return QMessageBox.warning(
                    self, "规则无效", "最低张数不得超过目标。"
                )
            earlier = self.rules if action == "新增" else self.rules[:i]
            if new.enabled:
                conflicts = [str(j) for j, old in enumerate(earlier, 1)
                             if old.enabled and old.reason == new.reason and
                             (new.reason == "成品" or set(old.materials.split(",")) & set(new.materials.split(",")))]
                if conflicts and not confirm(self, "规则重叠", "与第 " + "、".join(conflicts)
                                             + " 行重叠，重复项按前面的规则执行。仍要保存吗？"):
                    return
            if action == "新增":
                i = len(self.rules)
                self.rules.append(new)
            else:
                self.rules[i] = new
        self.refresh()
        self.rt.selectRow(i)

    def open_today(self):
        self.overview.mode.setCurrentIndex(0)
        self.overview.change_mode()
        self.tabs.setCurrentWidget(self.overview)

    def open_issues(self):
        self.day.setCurrentIndex(0)
        self.issues_only.setChecked(True)
        self.history()
        self.tabs.setCurrentWidget(self.pages["建批记录"])

    def update_daily_info(self, candidates):
        totals = defaultdict(int)
        for r in self.store.overview(str(datetime.now().date()), False):
            totals[r[1]] += 1
        self.daily_info.setText(
            f"今日（全部工厂）   已核实 {totals['已核实']} 张    ERP 已建批 {totals['ERP 已建批']} 张    "
            f"未入批 {totals['未入批']} 张    异常或暂缓 {totals['异常或暂缓']} 张    历史待查 {len(candidates)} 批")

    def history(self):
        self.refresh_days()
        candidates = self.store.review_candidates()
        self.update_daily_info(candidates)
        only = self.issues_only.isChecked()
        self.records = self.store.history(self.day.currentData(), limit=-1 if only else 500)
        if only:
            self.records = [r for r in self.records if r[0] in candidates]
        fill(
            self.ht,
            [
                [
                    seq,
                    t,
                    candidates.get(job, s),
                    no,
                    d["layout"],
                    d.get("materials") or material_summary(d.get("items") or []) or "—",
                    hang_reason(d["rule"].get("reason")) or "—",
                    d["total"],
                ]
                for job, t, s, no, data, seq in self.records
                for d in [json.loads(data)]
            ],
        )

    def refresh_days(self):
        now = datetime.now().date()
        today = now.isoformat()
        previous = getattr(self, "history_day", now)
        if not self.busy:
            removed = self.store.prune_history(now)
            if removed:
                self.log(f"建批记录 · 已清理 {removed} 条超过 {Store.HISTORY_DAYS} 天的本地记录")
            self.history_day = now
        days = self.store.history_days()
        counts = dict(days)
        keep = self.day.currentData() if self.day.count() else today
        if keep == previous.isoformat():
            keep = today
        options = [(f"全部 · {sum(counts.values())} 条", "")]
        options.append((f"今天 · {counts.get(today, 0)} 条", today))
        options += [(f"{d} · {n} 条", d) for d, n in days if d != today]
        self.day.blockSignals(True)
        self.day.clear()
        for text, value in options:
            self.day.addItem(text, value)
        index = self.day.findData(keep)
        self.day.setCurrentIndex(index if index >= 0 else self.day.findData(today))
        self.day.blockSignals(False)

    def detail(self):
        i = self.ht.currentRow()
        if i < 0:
            return
        d = QDialog(self)
        d.setWindowTitle("批次明细")
        l = QVBoxLayout(d)
        text = QPlainTextEdit(
            json.dumps(json.loads(self.records[i][4]), ensure_ascii=False, indent=2)
        )
        text.setReadOnly(True)
        l.addWidget(text)
        d.resize(660, 520)
        d.exec()

    def recover(self):
        i = self.ht.currentRow()
        if self.busy or self.schedule or self.batch_running:
            return QMessageBox.information(self, "工厂端复核", "请先停止调度并等待当前任务结束。")
        if i < 0 or self.records[i][2] not in ("待核实", "已创建后解散", "已核实"):
            return QMessageBox.information(self, "工厂端复核", "请选择待核实、已核实或已创建后解散记录。")
        record = self.records[i]
        data = json.loads(record[4])
        scope = self.observed_scope()
        if not scope or not self.browser or scope[0] != data.get("factory"):
            return QMessageBox.warning(self, "工厂端复核", "请登录原工厂，打开订单审核页并选择原推单日期。")
        if record[2] == "待核实":
            prompt = "只读反查整批条码及订单。完全一致时回填批次号，无法确认时保持锁定。"
        else:
            prompt = (f"确认已在 ERP 解散批次 {record[3]}？将更新网页筛选，仅当全部 {len(data['items'])} 个条码"
                      "均回到未审核、无批次且订单匹配时解除本地锁。解锁后可重新建批。")
        if not confirm(self, "工厂端复核", prompt):
            return
        self.busy = True
        self.browser.setEnabled(False)
        self.worker.stop.clear()
        self.worker.pause.clear()
        self.update_execute_button()
        self.running_text = "工厂端复核中"
        self.show_activity()
        self.worker.queue.put(("recover", record, scope))

    def recovered(self, success, message):
        self.busy = False
        self.browser.setEnabled(True)
        if success:
            self.show_status()
        else:
            self.show_problem("复核未通过")
        self.log(message)
        self.update_execute_button()
        self.history()
        self.overview.reload()
        QMessageBox.information(self, "工厂端复核", message)

    def resolve(self, ok):
        i = self.ht.currentRow()
        if i < 0:
            return
        status = self.records[i][2]
        if self.busy or self.schedule or status not in self.store.OPEN_STATUS:
            return
        no = ""
        if ok:
            no, yes = QInputDialog.getText(
                self,
                "核实结果",
                "请输入已核对全部条码的批次号"
                if status == "待核实"
                else "请输入本条模拟记录对应的真实批次号（人工补录，不会提交审核）",
            )
            if not yes or not no.strip():
                return
        elif not confirm(
            self, "解除锁定", "确定已在 ERP 逐条核实本批未创建？解锁后可能重新提交。"
        ):
            return
        self.store.finish(self.records[i][0], no.strip(), "人工核实")
        self.history()

    def sync_batch_list(self, manual=False):
        if manual and not self.pulls.enabled and self.overview.mode.currentIndex() != 2:
            self.batch_last = datetime.min
            self.overview.mode.setCurrentIndex(2)
            return
        now = datetime.now()
        day = str(now.date())
        factory = self.worker.factory_id
        if factory and factory != self.overview.factory:
            self.overview.factory = factory
            self.batch_last = datetime.min
            self.overview.batch_notice = ""
            self.overview.reload()
        if self.batch_running:
            return
        interval = self.pulls.refresh_interval if self.pulls.enabled else timedelta(minutes=10)
        if (not manual and self.batch_last.date() == now.date()
                and timedelta() <= now - self.batch_last < interval):
            return
        if self.pulls.enabled and factory != self.pulls.factory:
            return
        state = self.webstate.text()
        check_in_background = self.pulls.enabled and "网页待确认" in state
        if not self.browser or not factory or ("已登录" not in state and not check_in_background):
            self.overview.batch_notice = "等待订单审核页确认登录。若持续等待，请在方果 ERP 点「返回订单审核」。"
            if self.overview.isVisible():
                self.overview.check_refresh()
            return
        self.batch_running = True
        self.overview.batch_sync.setEnabled(False)
        self.overview.batch_notice = "后台同步今日批次、套图和印刷进度中…"
        self.overview.reload()

        retry_delays = (2000, 5000)
        attempt = 0

        def read():
            nonlocal attempt, now
            if self.worker.closing.is_set():
                return
            now = datetime.now()
            if str(now.date()) != day or factory != self.worker.factory_id:
                return finish({})
            attempt += 1
            self.browser.factory_views.sync_batches(factory, day, finish)

        def finish(data):
            checked = datetime.now()
            current = str(checked.date()) == day and factory == self.worker.factory_id
            if current and data.get("batchChanged") and attempt <= len(retry_delays):
                delay = retry_delays[attempt - 1]
                self.log(f"批次同步第 {attempt} 次读取 · {data['error']}，{delay // 1000} 秒后重查")
                QTimer.singleShot(delay, read)
                return
            self.batch_running = False
            self.overview.batch_sync.setEnabled(True)
            if not current:
                self.batch_last = datetime.min
                self.overview.batch_notice = ""
                self.overview.reload()
                return
            self.batch_last = checked
            self.pulls.ready = False
            try:
                if "error" in data:
                    raise ValueError(data["error"])
                if data.get("factory") != factory or not isinstance(data.get("rows"), list):
                    raise ValueError("后台批次工厂或数据不符")
                stamp = checked.strftime("%H:%M:%S")
                remember_printed(self.store, day, data)
                snapshot = dict(
                    data, day=day, checked=stamp,
                    started=now.isoformat(" ", timespec="microseconds"))
                self.store.put("latest_batch_list", snapshot)
                self.pulls.sync_consumed = False
                self.pulls.ready = True
                self.overview.batch_notice = ""
                self.history()
            except (ValueError, sqlite3.Error) as ex:
                detail = f"连续 {attempt} 次读取有变化 · " if data.get("batchChanged") else ""
                self.overview.batch_notice = f"同步失败 · {detail}{str(ex)[:140]}，稍后自动重试。"
                self.log(self.overview.batch_notice)
            self.overview.reload()

        read()

    def review_plan(self, payload):
        try:
            self.edit_batches(payload)
        finally:
            self.worker.reply.set()

    def edit_batches(self, payload):
        batches, rules, now = payload
        dialog = QDialog(self)
        dialog.setWindowTitle("半自动 · 调整本轮计划")
        dialog.resize(880, min(560, 184 + 44 * len(batches)))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("填 0 跳过该批。同批同单不拆，缩量后未达最低张数则整批暂缓。跨批同单可能只提交部分。"))
        table = QTableWidget(len(batches), 5)
        table.setHorizontalHeaderLabels(["执行顺序", "规则及材质", "原计划", "张数上限", "实际计划"])
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(44)
        layout.addWidget(table)
        total = QLabel()
        order = list(range(len(batches)))
        limits = [count(b) for _, b in batches]
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText("进入逐批确认")
        buttons.button(QDialogButtonBox.Cancel).setText("取消计划")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        def selection():
            return [(i, limits[i]) for i in order]

        def update():
            picked, omitted = select_batches(batches, rules, selection(), now)
            codes = {x.code for _, batch in picked for x in batch}
            for row_id, i in enumerate(order):
                n = sum(x.qty for x in batches[i][1] if x.code in codes)
                table.setItem(row_id, 4, cell(f"{n} 张" if n else "暂缓"))
            total.setText(f"执行 {len(picked)} 批，共 {len(codes)} 张    ·    本次排除 {count(omitted)} 张")
            ok.setEnabled(bool(picked))

        def change(i, value):
            limits[i] = value
            update()

        def render():
            for pos, i in enumerate(order):
                index, batch = batches[i]
                rule = rules[index].for_items(batch)
                label = rule.label
                if rule.split_name or (rule.reason == "成品" and not rule.grouped_finished):
                    label += " · " + material_summary(batch)
                for col, value in enumerate((pos + 1, label, f"{count(batch)} 张")):
                    item = cell(value)
                    item.setToolTip(str(value))
                    table.setItem(pos, col, item)
                field = QSpinBox()
                field.setRange(0, count(batch))
                field.setValue(limits[i])
                field.valueChanged.connect(lambda value, key=i: change(key, value))
                table.setCellWidget(pos, 3, field)
            update()

        def move(delta):
            i = table.currentRow()
            j = i + delta
            if i >= 0 and 0 <= j < len(order):
                order[i], order[j] = order[j], order[i]
                render()
                table.selectRow(j)

        row(layout, button("上移", lambda: move(-1)), button("下移", lambda: move(1)), total, None, buttons)
        render()
        table.selectRow(0)
        try:
            if dialog.exec():
                self.worker.selection = selection()
        finally:
            dialog.deleteLater()

    def choose_counts(self, entries):
        dialog = QDialog(self)
        dialog.setWindowTitle("选择本轮建批张数")
        form = QFormLayout(dialog)
        form.addRow(QLabel("默认全部可用张数。填 0 跳过，同类同订单不拆，实际张数可能少于所选。"))
        fields = {}
        for index, label, total in entries:
            field = QSpinBox()
            field.setRange(0, total)
            field.setValue(total)
            fields[index] = field
            form.addRow(f"{label} · 可用 {total} 张", field)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            self.worker.limits = {i: field.value() for i, field in fields.items()}
        self.worker.reply.set()

    def ask(self, desc):
        previous = self.tabs.currentWidget()
        self.worker.decision = "stop"
        try:
            self.tabs.setCurrentWidget(self.pages["方果 ERP"])
            box = QMessageBox(self)
            box.setWindowTitle("半自动 · 请核对 ERP 已选订单")
            box.setTextFormat(Qt.PlainText)
            summary, _, details = desc.partition("\n\n")
            box.setText(summary)
            dates = self.bound_scope[1] if self.bound_scope else ()
            period = ("推单日期 " + " 至 ".join(dates) + "\n") if dates else ""
            box.setInformativeText(period + "确认后将再次核对并真实建批。跳过会暂缓本轮同一订单的后续条码，停止将结束调度。")
            box.setDetailedText("订单号 / 条码 / 张数\n" + details)
            submit = box.addButton("确认建批", QMessageBox.AcceptRole)
            skip = box.addButton("跳过本批", QMessageBox.ActionRole)
            stop = box.addButton("停止全部任务", QMessageBox.RejectRole)
            box.setDefaultButton(stop)
            box.setEscapeButton(stop)
            timer = QTimer(box)
            def expire():
                if (self.worker.stop.is_set() or self.worker.pause.is_set()
                        or datetime.now() >= self.worker.confirm_until):
                    box.reject()
            timer.timeout.connect(expire)
            timer.start(300)
            box.exec()
            timer.stop()
            if box.clickedButton() is submit:
                self.worker.decision = "submit"
            elif box.clickedButton() is skip:
                self.worker.decision = "skip"
            box.deleteLater()
        finally:
            if previous is not None:
                self.tabs.setCurrentWidget(previous)
            self.worker.reply.set()

    def update_execute_button(self):
        self.manual_quantity.setVisible(self.mode.currentIndex() == 0 and
                                        (self.trigger.currentIndex() == 0 or bool(self.schedule)))
        self.manual_quantity.setEnabled(not self.busy)
        self.plan_check.setVisible(self.mode.currentIndex() == 1 and self.trigger.currentIndex() == 0)
        self.plan_check.setEnabled(not self.busy)
        paused = self.worker.pause.is_set()
        self.pause_button.setText("继续" if paused else "暂停")
        self.pause_button.setEnabled(bool(self.busy or self.schedule))
        self.stop_button.setEnabled(bool(self.busy or self.schedule))
        preview = self.schedule and self.mode.currentIndex() == 0
        self.execute_button.setEnabled(not self.busy and not paused and bool(not self.schedule or preview))
        if preview:
            self.execute_button.setText("立即模拟一次")
            self.execute_button.setToolTip("按当前时间手动模拟，不占用计划次数，不影响后续模拟条码。")
        else:
            action = (
                ("开始模拟", "启动循环", "启动定时计划"),
                ("开始逐批确认", "循环逐批确认", "定时逐批确认"),
                ("自动提交一次", "循环自动提交", "定时自动提交"),
            )[self.mode.currentIndex()][self.trigger.currentIndex()]
            self.execute_button.setText("调度中" if self.schedule else action)
            self.execute_button.setToolTip("")

    def lock_schedule(self, locked):
        self.update_execute_button()
        for field in (self.mode, self.trigger, self.interval, self.urgent):
            field.setEnabled(not locked)
        self.plan_button.setVisible(locked or self.trigger.currentIndex() == 2)
        self.plan_button.setText("查看今日计划" if locked else "编辑定时计划")

    def observed_scope(self):
        return getattr(getattr(self.worker, "erp", None), "observed_scope", None)

    def check_review_date(self, scope):
        if not self.keep_today.isChecked() or is_today_range(scope, str(datetime.now().date())):
            return True
        QMessageBox.warning(self, "推单日期待确认", "请等订单审核页恢复今天全天后再启动。若要使用其他日期，请先取消勾选「推单日期保持今天全天」。")
        return False

    def begin(self):
        if self.busy:
            return
        if self.schedule:
            if self.mode.currentIndex() or self.worker.pause.is_set():
                return
            self.log("立即模拟一次 · 不占用定时任务次数")
            return self.start("run", extra_preview=True)
        if self.browser is None:
            self.open_factory()
            return
        trigger = self.trigger.currentIndex()
        mode = self.mode.currentIndex()
        plan = self.plan_view()
        scope = self.observed_scope()
        if not self.check_review_date(scope):
            return
        if (mode or trigger) and (not scope or scope[0] != plan.boot[1] or "已登录" not in self.webstate.text()):
            return QMessageBox.warning(self, "启动检查", "请返回订单审核页，确认登录工厂和推单日期。")
        detail = ""
        if trigger == 2:
            plan.authorized_day = datetime.now().date()
            if not plan.boot[1] or "已登录" not in self.webstate.text():
                return QMessageBox.warning(self, "定时执行", "请先登录工厂")
            if not plan.tasks or any(not resolve(t, self.rules, self.morning) for t in plan.tasks):
                msg = "请启用至少一项任务，并检查各任务的建批规则。"
                return QMessageBox.warning(self, "定时计划", msg)
            detail = f"\n仅执行 {plan.authorized_day} 当天计划，结束后自动停止。\n" + "\n".join(
                f'{timing(t)} {t["name"]} · {condition(t)} · {GROUPS[t["group"]]}' for t in plan.tasks)
        if mode:
            effect = "每批核对后，点击「确认建批」才会提交。" if mode == 1 else "将自动审核建批，不再逐批确认。"
            when = ("仅执行一轮。", f"立即执行，每轮结束 {self.interval.value()} 分钟后重复，直到停止。",
                    "仅按今日计划执行，结束后自动停止。")[trigger]
            prompt = f"{self.mode.currentText()} · {self.trigger.currentText()}"
            info = (f"工厂 {scope[0]} · 推单日期 {' 至 '.join(scope[1])}\n"
                      f"{when}\n{effect}\n请确认订单已同步，是否启动？")
            if not confirm(self, "开启真实操作", prompt + detail, info=info):
                return
        self.store.put("interval", self.interval.value())
        self.store.put("urgent", self.urgent.value())
        self.bound_scope = scope
        if not trigger:
            return self.start("run")
        self.worker.pause.clear()
        self.schedule = trigger
        self.daily = plan if trigger == 2 else None
        self.next = datetime.now()
        self.show_activity()
        self.log("调度已启动，请保持程序运行。" + detail)
        self.lock_schedule(True)
        self.tick()

    def run_task(self, t, plan, manual=False):
        now = datetime.now()
        mode, factory = plan.boot
        if manual:
            if self.busy or self.schedule:
                return
            if not factory or factory != self.worker.factory_id or "已登录" not in self.webstate.text():
                return QMessageBox.warning(self, "立即执行", "请登录工厂并确认工厂编号。")
            plan.refresh(now)
            if t["id"] in plan.records and not plan.records[t["id"]].endswith("已跳过"):
                return QMessageBox.warning(self, "今日已处理", plan.records[t["id"]])
            scope = self.observed_scope()
            if not self.check_review_date(scope):
                return
            if not scope or scope[0] != factory:
                return QMessageBox.warning(self, "立即执行", "请返回订单审核页，确认工厂和推单日期。")
            if not confirm(self, "立即执行", f'{t["name"]} · {self.mode.currentText()}，忽略时间和数量条件，占用今日执行次数。\n' + self.scope_label.text()):
                return
            self.bound_scope = scope
        rules = resolve(t, self.rules, self.morning)
        if not rules:
            return QMessageBox.warning(self, "规则不可用", "请检查此任务的建批规则。")
        if not plan.claim(t, now, manual):
            return
        self.active_task = plan, t
        self.log("定时任务 · " + t["name"])
        for rule in rules:
            self.log("生效规则 · " + rule_details(rule))
        action = "morning" if t["group"] == 0 else ("run" if mode else "node")
        probe = not manual and t["kind"] in (1, 2) and now.strftime("%H:%M") < t["end"]
        window = not manual and action == "morning" and t["kind"] == 3
        deadline = t["end"] if probe or window else ""
        if not manual and t["id"] == "last":
            deadline = min(deadline or "17:00", "17:00")
        self.start(action, plan.boot, rules, t["minimum"] if probe else 0, deadline)

    def end_daily(self):
        self.stop()
        self.log("当天计划已结束。下次请确认订单同步后重新启动。")
        self.update_today()

    def tick(self):
        now = datetime.now()
        if not self.busy and self.history_day != now.date() and not QApplication.activeModalWidget():
            self.history()
        if self.daily and self.daily.authorized_day and self.daily.authorized_day != now.date():
            self.end_daily()
            return
        if self.worker.pause.is_set():
            return
        if self.busy:
            if self.daily and self.daily.day == now.date():
                self.daily.collect(now)
            return
        if self.daily:
            t = self.daily.take(now)
            if t:
                self.run_task(t, self.daily)
            elif all(task["id"] in self.daily.records for task in self.daily.tasks):
                self.end_daily()
                return
            self.update_today()
        elif self.schedule == 1 and now >= self.next:
            self.start("run")

    def start(self, action, boot=None, node_rules=None, minimum=0, deadline="", extra_preview=False):
        if self.busy or (self.schedule and action != "run" and boot is None):
            return
        if boot is None and action == "run":
            action = shift_action(datetime.now())
        self.action = action
        rules = node_rules or (resolve({"group": 0}, self.rules, self.morning) if action == "morning" else production_rules(self.rules))
        specs = [] if action == "morning" else independent_rules(self.store)
        rules = [replace(r, splits=specs if r.allows_splits else []) for r in rules]
        mode, factory = boot or (self.mode.currentIndex(), None)
        if not mode and action == "run" and not self.schedule and boot is None and not self.manual_quantity.isChecked():
            extra_preview = True
        self.extra_preview = extra_preview
        if extra_preview:
            mode = 0
            factory = self.daily.boot[1] if self.daily else self.worker.factory_id
        if action in ("run", "demo", "morning", "node"):
            self.reset_results(
                ({"morning": "早班 · ", "node": "节点 · "}.get(action, ""))
                + ("示例" if action == "demo" else self.mode.itemText(mode).split(" ·")[0])
                + "  "
                + datetime.now().strftime("%H:%M:%S"), rules
            )
            self.summary.setText("正在查询，表格将逐行更新。")
        self.busy = True
        self.update_execute_button()
        if self.browser and action in ("run", "morning", "node"):
            self.browser.setEnabled(False)
        self.running_text = {"demo": "正在预览示例", "test": "正在只读测试"}.get(
            action, "正在建批" if mode else "正在模拟")
        self.show_status(self.running_text)
        scope = self.bound_scope if action in ("run", "morning", "node") else None
        if scope and not factory:
            factory = scope[0]
        self.worker.stop.clear()
        self.worker.pause.clear()
        self.worker.queue.put(
            (
                action,
                rules, mode, self.urgent.value(), factory,
                (action == "run" and boot is None and
                 ((mode == 0 and self.manual_quantity.isChecked() and (not self.schedule or extra_preview))
                  or (mode == 1 and self.plan_check.isChecked() and not self.schedule))),
                minimum, deadline, boot is not None, extra_preview,
                *([scope] if scope else []),
            )
        )

    def pause(self):
        if not (self.busy or self.schedule):
            return
        if self.worker.pause.is_set():
            self.worker.pause.clear()
            self.show_activity()
        else:
            self.worker.pause.set()
            self.show_status("正在暂停" if self.busy else "已暂停", "#a4500b")
        self.update_execute_button()

    def stop(self):
        self.bound_scope = None
        self.daily = None
        self.schedule = None
        if self.busy and not self.worker.stop.is_set():
            self.log("已收到停止请求，正在结束当前操作并核对勾选状态。")
        self.worker.stop.set()
        self.worker.pause.clear()
        self.lock_schedule(False)
        self.show_status("正在停止" if self.busy else "")

    def done(self, success):
        if not self.schedule:
            self.bound_scope = None
        if self.browser:
            self.browser.setEnabled(True)
        self.busy = False
        if self.active_task:
            plan, task = self.active_task
            self.active_task = None
            plan.finish(task, datetime.now(), success, self.worker.waiting_morning,
                        self.worker.expired, self.worker.plan_detail)
            self.update_today()
        cancelled = not success and self.extra_preview and self.schedule and self.worker.preview_cancelled
        stopped = self.worker.stop.is_set()
        if cancelled:
            self.summary.setText("已取消本次手动模拟，原调度继续。")
        elif not success:
            if self.action in ("run", "demo", "morning", "node"):
                for i in range(self.results.rowCount()):
                    if self.results.item(i, 4).text() == "已查到 · 待分批":
                        self.set_result(i, (None, None, self.results.item(i, 2).text()), "已查到 · 未分批", self.results.item(i, 4).toolTip().split("，")[0] + "，本轮中止，未分批")
                    elif self.results.item(i, 4).text() in ("待查询", "查询中", "核对中"):
                        self.set_result(i, None, "未完成", "任务提前中止")
                    elif self.results.item(i, 4).text() == "已计划":
                        self.results.item(i, 4).setText("未执行")
                self.summary.setText("本轮已中止，已完成的批次保留原状态。请查看异常行和详细日志。")
            self.stop()
            self.log("本轮已停止，请按上方具体提示处理。")
            QApplication.alert(self)
            QApplication.beep()
        if not self.extra_preview:
            self.next = datetime.now() + timedelta(minutes=self.interval.value())
        if success or cancelled or stopped:
            self.show_activity()
        else:
            self.show_problem("任务中止")
        self.extra_preview = False
        self.update_execute_button()
        self.history()
        if self.worker.verified_codes:
            self.overview.reload()

    def closeEvent(self, event):
        self.stop()
        if self.busy:
            event.ignore()
            self.log("等待当前操作结束后请再关闭。")
            return
        self.pulls.timer.stop()
        self.pulls.pool.shutdown(wait=False, cancel_futures=True)
        self.timer.stop()
        if self.browser:
            self.browser.closed = True
        self.worker.closing.set()
        self.worker.queue.put(None)
        self.worker.wait()
        if self.browser:
            self.browser.dispose()
        event.accept()


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Fangguo.AutoBatchCreation")
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("assets") / "fangguo.ico")))
    root = Path(os.environ["LOCALAPPDATA"]) / "FangguoBatch"
    if "--smoke" in sys.argv or "--web-smoke" in sys.argv:
        import tempfile

        root = Path(tempfile.mkdtemp())
    root.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(root / "running.lock"))
    if not lock.tryLock(0):
        QMessageBox.warning(None, "方果自动建批", "本机当前用户已有实例运行")
        sys.exit(1)
    app.setStyle("Fusion")
    app.setStyleSheet("""
    QWidget{font:14px 'Microsoft YaHei UI';color:#192f49;background:#f4f7fb}
    QLabel#title{font-size:23px;font-weight:bold;color:#153657}
    QTabBar::tab{padding:12px 30px;color:#556987}
    QTabBar::tab:selected{color:#115cc1;border-bottom:3px solid #1966cb;background:white}
    QTabWidget::pane{border:1px solid #dae3ed}
    QPushButton,QLineEdit,QComboBox,QSpinBox,QTimeEdit{background:white;border:1px solid #ccd9e7;border-radius:6px;padding:8px 12px}
    QPushButton:hover{border-color:#176ade;color:#176ade}
    QPushButton#primary{background:#155ac0;color:white;border:none;padding:10px 24px}
    QTableWidget,QPlainTextEdit{background:white;alternate-background-color:#edf4fa;border:1px solid #dae3ed;padding:6px;selection-background-color:#2465b8;selection-color:white}
    QHeaderView::section{background:#e6edf6;padding:8px;border:none}
    """)
    win = Window(root)
    if "--web-smoke" in sys.argv:
        win.setAttribute(Qt.WA_DontShowOnScreen)
    win.show()
    if "--web-smoke" in sys.argv:
        win.open_factory()

        def check_login():
            win.browser.page().runJavaScript(
                "location.hostname==='fangguo.com' && document.body.innerText.includes('密码登录')",
                1,
                lambda ok: win.close() if ok else None,
            )

        for ms in (5000, 10000, 16000):
            QTimer.singleShot(ms, check_login)
        QTimer.singleShot(20000, lambda: app.exit(3))
    elif "--smoke" not in sys.argv:
        win.open_factory()
    if "--smoke" in sys.argv:
        win.worker.done.connect(lambda ok: QTimer.singleShot(100, win.close))
        win.start("demo")
    sys.exit(app.exec())
