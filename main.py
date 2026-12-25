import sys, os, re
from pathlib import Path
from PySide6.QtWidgets import *
from PySide6.QtCore import Qt, QTimer, QTime, QLockFile, QEvent
from engine import *
from worker import Worker
from rule_picker import ChoiceButton, RuleSync
from PySide6.QtCore import QUrl
from embedded import Browser, URL
from PySide6.QtGui import QColor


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


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.verticalHeader().setDefaultSectionSize(40)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    return t


def fill(t, data):
    t.setRowCount(len(data))
    for i, values in enumerate(data):
        for j, v in enumerate(values):
            cell = QTableWidgetItem(str(v))
            cell.setToolTip(str(v))
            t.setItem(i, j, cell)


def clean(s):
    return ",".join(
        dict.fromkeys(filter(None, [v.strip() for v in re.split("[,，、]", s)]))
    )


def confirm(parent, title, desc):
    m = QMessageBox(parent)
    m.setWindowTitle(title)
    m.setTextFormat(Qt.PlainText)
    m.setText(desc.split("\n")[0])
    if "\n" in desc:
        m.setDetailedText(desc)
    m.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    m.setDefaultButton(QMessageBox.No)
    return m.exec() == QMessageBox.Yes


class Window(QWidget):
    # 建批记录列宽：8 列全按权重铺满 viewport，短列保底宽度避免时间等被截断。
    HISTORY_WEIGHTS = {0: 0.45, 1: 1.1, 2: 0.5, 3: 0.9, 4: 0.9, 5: 1.3, 6: 0.45, 7: 0.55}
    HISTORY_MIN = {0: 60, 1: 172, 2: 70, 3: 88, 4: 80, 5: 90, 6: 58, 7: 80}

    def __init__(self, root):
        super().__init__()
        self.setWindowTitle("方果自动建批  ·  工厂端    0.4.13  内置版")
        self.resize(1170, 825)
        self.store = Store(root / "jobs.db")
        saved = self.store.get("followup_rules", None)
        if saved is None:
            legacy = self.store.get("rules", None)
            source = ([Rule(**d) for d in legacy] if legacy is not None else
                      [Rule(reason=k, materials=m) for m in ("吸水皮革", "双面格,防辣椒油")
                       for k in ("单件", "多件")] + [Rule(reason="成品")] +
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
        self.node_day = None
        self.ran_nodes = set()
        self.shift_plan = None
        self.auto_pending = False
        self.busy = False
        self.schedule = None
        self.worker = Worker(root)
        self.worker.message.connect(self.log)
        self.worker.done.connect(self.done)
        self.worker.ask.connect(self.ask)
        self.worker.quantities.connect(self.choose_counts)
        self.webstate = QLabel("网页 · 未检测")
        self.apistate = QLabel("API · 未测试")
        self.worker.session.connect(self.set_session)
        self.worker.sync_ready.connect(self.synced)
        self.worker.api_state.connect(lambda s: self.apistate.setText("API · " + s))
        self.root = root
        self.browser = None
        box = QVBoxLayout(self)
        box.setContentsMargins(26, 22, 26, 24)
        box.setSpacing(16)
        title = QLabel("方果   /   自动建批")
        title.setObjectName("title")
        self.state = QLabel("就绪")
        row(
            box,
            title,
            None,
            self.webstate,
            self.apistate,
            self.state,
            button("打开方果", self.open_factory),
        )
        self.tabs = tabs = QTabWidget()
        box.addWidget(tabs)

        def page(name):
            w = QWidget()
            tabs.addTab(w, name)
            l = QVBoxLayout(w)
            l.setContentsMargins(16, 16, 16, 16)
            l.setSpacing(14)
            return l

        home = page("运行控制")
        self.scope_label = QLabel("请在软件内登录方果并选择推单日期")
        self.scope_label.setStyleSheet("color:#124e8d;font-weight:bold")
        self.worker.display.connect(self.scope_label.setText)

        self.mode = combo(["模拟运行", "半自动 · 逐批确认", "全自动 · 直接提交"])
        self.trigger = combo(["手动执行", "间隔循环", "每日定时", "班次时间表"])
        self.minimum_orders = spin(self.store.get("morning_orders", 30))
        self.minimum_orders.valueChanged.connect(self.change_minimum)
        self.interval = spin(self.store.get("interval", 5), 1440)
        self.times = QLineEdit(self.store.get("times", "09:00,12:00,17:00"))
        self.urgent = spin(self.store.get("urgent", 60), 1440)
        self.key = QLineEdit()
        self.key.textChanged.connect(lambda: self.apistate.setText("API · 未测试"))
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("填写工厂 API Key，普通模拟可留空")
        self.boot = button("", self.configure_boot)
        self.boot_label()
        self.build_settings(home)
        row(
            home,
            button("执行 / 启动调度", self.begin, True),
            button("暂停 / 继续", self.pause),
            button("停止调度与任务", self.stop),
            None,
            button("使用示例数据预览", lambda: self.start("demo")),
        )
        self.stats = QLabel()
        self.caption = QLabel("本轮查询结果")
        self.caption.setStyleSheet("font-size:16px;font-weight:bold")
        row(home, self.caption, None, self.stats, button("复制表格", self.copy_results))
        self.results = table(["规则", "计划订单数", "计划张数", "执行状态"])
        self.results.verticalHeader().hide()
        self.results.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in [(1, 135), (2, 135), (3, 230)]:
            self.results.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            self.results.setColumnWidth(col, width)
        self.results.setMinimumHeight(206)
        home.addWidget(self.results, 1)
        self.summary = QLabel(
            "每个不同条码计 1 张。沿用内置页日期，模拟运行不提交审核。"
        )
        self.summary.setWordWrap(True)
        home.addWidget(self.summary)
        self.note = QPlainTextEdit()
        self.note.setReadOnly(True)
        self.note.setMaximumHeight(94)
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
        self.factory = page("方果 ERP")
        self.factory_tab = tabs.count() - 1
        row(
            self.factory,
            "在此登录并选择推单日期，切回运行控制后保留当前页面。",
            None,
            button("返回订单审核", self.return_review),
            button("运行控制", lambda: tabs.setCurrentIndex(0), True),
        )
        self.worker.web_request.connect(self.request_web)
        tabs.currentChanged.connect(self.on_tab)
        self.worker.start()
        rl = page("后续建批规则")
        row(
            rl,
            *[
                button(x, lambda a=x: self.edit(a), x == "新增")
                for x in ["新增", "修改", "复制", "启停", "上移", "下移", "删除"]
            ],
            None,
        )
        self.rt = table(
            [
                "状态",
                "挂起原因",
                "材质",
                "排版",
                "目标张数",
                "最低张数",
                "尾单截止",
                "越界处理",
            ]
        )
        self.rt.cellDoubleClicked.connect(lambda *_: self.edit("修改"))
        rl.addWidget(self.rt)
        rl.addWidget(
            QLabel(
                "PU 和镜面组启用的材质同时查单件和多件，合批时沿用首条规则的目标张数。其余生产分单多件，成品按材质分组。"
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
            None,
            button("同步批次号", self.sync_batches),
            button("核实已创建", lambda: self.resolve(True)),
            button("确认未创建并解除锁定", lambda: self.resolve(False)),
        )
        self.ht = table(
            ["编号", "时间", "状态", "批次号", "挂起原因", "类别", "张数", "方案"]
        )
        # 短列固定宽度，批次号/挂起原因/类别按 1:1:1.4 分摊剩余宽度，单列有上限。
        self.ht.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.ht.horizontalHeader().setDefaultAlignment(Qt.AlignCenter)
        self.ht.setWordWrap(False)
        self.ht.setStyleSheet("QTableWidget::item{padding:0 10px}")
        self.ht.viewport().installEventFilter(self)
        self.fit_history_widths()
        self.ht.cellDoubleClicked.connect(lambda *_: self.detail())
        hl.addWidget(self.ht)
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
            lambda i, j: self.note.setPlainText(self.results.item(i, 3).toolTip())
        )
        self.refresh()
        self.history()
        if self.store.pending():
            self.log("有待核实批次，请先到记录页处理。")
        self.log(
            "软件内登录后自动识别工厂与日期。只读测试仅检查 API。模拟运行可不填 Key，不会提交审核。"
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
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
        grid.setSpacing(8)
        grid.addWidget(self.scope_label, 0, 0, 1, 2)
        grid.addWidget(button("查看审核页", self.open_factory), 0, 2)
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background:#e3ebf5")
        grid.addWidget(divider, 1, 0, 1, 3)

        def section(index, title, *fields, action=None):
            label = QLabel(title)
            label.setObjectName("section")
            grid.addWidget(label, index, 0)
            line = QHBoxLayout()
            line.setSpacing(10)
            for field in fields:
                line.addWidget(QLabel(field) if isinstance(field, str) else field)
            if action is None:
                line.addStretch()
            else:
                grid.addWidget(action, index, 2)
            grid.addLayout(line, index, 1, 1, 2 if action is None else 1)

        # Qt drops native arrows when the subcontrols have custom borders.
        for field in (self.mode, self.trigger, self.urgent, self.interval, self.minimum_orders):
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
        self.minimum_orders.setSuffix(" 单")
        mode_hint = QLabel()
        mode_hint.setObjectName("hint")
        def describe_mode(index):
            mode_hint.setText(("只预览结果，不提交审核", "每批确认后真实提交", "自动真实提交，无需逐批确认")[index])
            mode_hint.setStyleSheet("color:#b54708" if index else "color:#08755d")

        self.mode.currentIndexChanged.connect(describe_mode)
        describe_mode(self.mode.currentIndex())
        section(2, "运行方式", self.mode, mode_hint, "急单阈值", self.urgent)
        self.urgent.setToolTip("距截止时间不足设定分钟数的订单优先处理")
        hint = QLabel()
        hint.setObjectName("hint")
        self.times.setMinimumWidth(210)
        def describe_trigger(index):
            self.interval.setVisible(index == 1)
            self.times.setVisible(index == 2)
            hint.setText(("点击执行后运行一次", "首次立即运行，之后按间隔重复",
                          "多个时间用英文逗号分隔，如 09:00,17:00", "按早班条件和后续时间点执行，仅今天有效")[index])

        self.trigger.currentIndexChanged.connect(describe_trigger)
        section(3, "触发方式", self.trigger, self.interval, self.times, hint)
        describe_trigger(self.trigger.currentIndex())
        current = button("按当前时间执行", self.morning)
        current.setToolTip("08:30 前执行早班检查，之后按上方触发方式执行")
        section(4, "班次设置", "08:30 前满", self.minimum_orders, "触发早班", current,
                button("设置后续模拟时间", self.edit_nodes), self.boot)
        self.boot.setToolTip("开启后加密保存密钥，下次启动并登录对应工厂后按时间表模拟")
        self.key.setMaximumWidth(500)
        section(5, "官方接口", self.key, "真实提交和启动时自动模拟需填写",
                action=button("只读测试", lambda: self.start("test")))

    def boot_label(self):
        factory = self.store.get("boot_factory", "")
        self.boot.setText(f"关闭自动模拟（工厂 {factory}）" if factory else "开启自动模拟（启动时）")

    def configure_boot(self):
        if self.busy or self.schedule:
            return self.log("请先停止任务")
        if self.store.get("boot_factory", ""):
            self.store.put("boot_factory", "")
            self.store.put("boot_secret", "")
        else:
            factory = self.worker.factory_id
            key = self.key.text().strip()
            if not key or not factory or "已登录" not in self.webstate.text():
                return QMessageBox.warning(self, "启动自动模拟", "请先登录工厂并填写官方 API Key")
            if not confirm(self, "开启启动自动模拟",
                           f"工厂 {factory}，将用 Windows 当前用户加密保存 Key。下次起每次打开程序，登录后按网页推单日期和时间表自动模拟运行，不再自动真实建批。真实建批请手动执行。"):
                return
            import win32crypt
            secret = win32crypt.CryptProtectData(key.encode(), "FangguoBatch", None, None, None, 1)
            self.store.put("boot_secret", secret.hex())
            self.store.put("boot_factory", factory)
        self.boot_label()

    def morning(self):
        if self.busy or self.schedule:
            return
        if shift_action(datetime.now()) == "run":
            self.begin()
            return
        if self.mode.currentIndex() and not confirm(self, "早班真实提交",
                self.scope_label.text() + "\n将审核标准单件和全部材质、颜色的成品，成品单件和多件分别建批。"):
            return
        self.start("morning")

    def startup(self):
        if not self.auto_pending or self.busy or self.schedule or "已登录" not in self.webstate.text():
            return
        self.auto_pending = False
        factory = self.store.get("boot_factory", "")
        self.tabs.setCurrentIndex(0)
        self.log(
            "启动后只做模拟运行，不自动审核建批"
            + (f"（绑定工厂 {factory}）" if factory else "")
            + "。真实建批请在运行控制手动执行。"
        )
        self.arm_nodes((0, "", factory or self.worker.factory_id), custom=True)
        self.tick()

    def change_minimum(self, value):
        self.store.put("morning_orders", value)
        if self.shift_plan and not self.schedule:
            self.shift_plan.minimum = value

    def reset_results(self, label, rules=None):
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
        self.results.setRowCount(len(self.names))
        for i in range(len(self.names)):
            self.set_result(i, None, "待查询", "")
        self.note.setPlainText("数量按本轮最终计划统计。点击行查看查询总数和未入批原因。")

    def query_result(self, index, counts, status, detail):
        for row in self.row_ranges[index]:
            self.set_result(row, counts, status, detail)

    def show_finished_rows(self, index, entries):
        # 防辣椒油独立批在查询完成后才确定，没有预建的表格行。
        if index == len(self.row_ranges):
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
        values = [
            self.names[i],
            *(counts if counts is not None else ("未获取", "未获取")),
            status,
        ]
        color = (
            "#087651"
            if status in ("通过", "已模拟", "已核实")
            else (
                "#ad430b"
                if status.endswith("超时")
                or "暂缓" in status
                or "缺件" in status
                or "核实" in status
                or "未读全" in status
                or "异常" in status
                else "#245bad" if status == "查询中" else "#495d76"
            )
        )
        for j, v in enumerate(values):
            item = QTableWidgetItem(str(v))
            if j in (1, 2):
                item.setTextAlignment(Qt.AlignCenter)
            if j == 3:
                item.setForeground(QColor(color))
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            item.setToolTip((detail or status) if j == 3 else str(v))
            self.results.setItem(i, j, item)

    def copy_results(self):
        lines = [["规则", "计划订单数", "计划张数", "执行状态"]]
        for i in range(self.results.rowCount()):
            lines.append([self.results.item(i, j).text() for j in range(4)])
        QApplication.clipboard().setText(
            "\n".join("\t".join(" ".join(c.split()) for c in line) for line in lines)
        )
        self.note.setPlainText(f"已复制 {len(lines)-1} 条规则及表头，可直接粘贴到 Excel。")

    def on_tab(self, i):
        if i == self.factory_tab and self.browser is None:
            self.browser = Browser(self.root, self)
            self.factory.addWidget(self.browser, 1)
            self.browser.setUrl(QUrl(URL))

    def open_factory(self):
        self.tabs.setCurrentIndex(self.factory_tab)

    def return_review(self):
        if self.busy:
            return
        if self.browser and self.browser.url().path() != QUrl(URL).path():
            self.browser.setUrl(QUrl(URL))
        elif self.browser and not self.browser.loaded:
            self.browser.reload()

    def request_web(self, packet):
        if self.browser is None:
            packet[1].put({"error": "请在「方果 ERP」内登录并选择推单日期"})
        else:
            self.browser.request(packet)

    def set_session(self, s):
        self.webstate.setText("网页 · " + s)
        if self.auto_pending and "已登录" in s:
            QTimer.singleShot(1200, self.startup)
        color = "#087651" if "已登录" in s else "#a4500b"
        self.webstate.setStyleSheet(f"font-weight:bold;color:{color};padding:6px")

    def log(self, s):
        self.console.appendPlainText(datetime.now().strftime("%H:%M:%S") + "    " + s)

    def refresh(self):
        self.store.put("followup_rules", list(map(asdict, self.rules)))
        fill(
            self.rt,
            [
                [
                    "启用" if r.enabled else "停用",
                    r.reason,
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
            reason = combo(["单件", "多件", "成品"])
            reason.setCurrentText(r.reason)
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
                if (
                    (reason.currentText() != "成品" and not mat.current)
                    or minimum.value() > target.value()
                ):
                    QMessageBox.warning(
                        d, "规则无效", "生产请选择材质，最低张数不得超过目标。"
                    )
                    return
                d.accept()

            save.clicked.connect(validate)
            sync = RuleSync(d, self.worker, reason, mat, col, save)
            f.insertRow(2, sync)

            def show_fields(value):
                production = value != "成品"
                f.setRowVisible(mat, production)
                f.setRowVisible(sync, production)
                minimum.setEnabled(production)
                if not production:
                    minimum.setValue(1)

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
            if action == "新增":
                i = len(self.rules)
                self.rules.append(new)
            else:
                self.rules[i] = new
        self.refresh()
        self.rt.selectRow(i)

    def eventFilter(self, obj, event):
        table = getattr(self, "ht", None)
        if event.type() == QEvent.Resize and table is not None and obj is table.viewport():
            self.fit_history_widths()
        return super().eventFilter(obj, event)

    def fit_history_widths(self):
        """按权重铺满 viewport：低于保底宽度的列先钉住，余量再按权重分，取整误差补回主列。"""
        total = self.ht.viewport().width()
        widths = {}
        free = dict(self.HISTORY_WEIGHTS)
        rest = total
        while free:
            weight = sum(free.values())
            part = {col: rest * share / weight for col, share in free.items()}
            low = [col for col, width in part.items() if width < self.HISTORY_MIN[col]]
            if not low:
                widths.update({col: int(width) for col, width in part.items()})
                break
            for col in low:
                widths[col] = self.HISTORY_MIN[col]
                rest -= self.HISTORY_MIN[col]
                del free[col]
            if rest <= 0:
                widths.update({col: self.HISTORY_MIN[col] for col in free})
                break
        gap = total - sum(widths.values())
        if gap > 0:
            widths[max(widths, key=lambda col: self.HISTORY_WEIGHTS[col])] += gap
        for col, width in widths.items():
            self.ht.setColumnWidth(col, width)

    def history(self):
        self.refresh_days()
        self.records = self.store.history(self.day.currentData())
        fill(
            self.ht,
            [
                [
                    seq,
                    t,
                    s,
                    no,
                    d["rule"]["reason"]
                    + (
                        " · " + d["rule"]["batch_materials"]
                        if d["rule"].get("batch_materials")
                        else ""
                    ),
                    d.get("materials") or material_summary(d.get("items") or []) or "—",
                    d["total"],
                    d["layout"],
                ]
                for _, t, s, no, data, seq in self.records
                for d in [json.loads(data)]
            ],
        )
        self.fit_history_widths()
        for i in range(self.ht.rowCount()):
            for j in range(self.ht.columnCount()):
                self.ht.item(i, j).setTextAlignment(Qt.AlignCenter)

    def refresh_days(self):
        today = datetime.now().strftime("%Y-%m-%d")
        days = self.store.history_days()
        counts = dict(days)
        keep = self.day.currentData() if self.day.count() else today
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
        self.store.finish(self.records[i][0], no.strip())
        self.history()

    def sync_batches(self):
        if self.busy or self.schedule:
            return self.log("请先停止任务")
        if not self.key.text().strip():
            return QMessageBox.warning(
                self, "同步批次号", "请先在「运行控制」填写工厂 API Key，仅用于只读反查批次号。"
            )
        i = self.ht.currentRow()
        picked = [self.records[i]] if i >= 0 else self.records
        jobs = [
            (job, ts, [(x["order"], x["code"]) for x in json.loads(data)["items"]])
            for job, ts, _, no, data, _ in picked
            if not no
        ]
        if not jobs:
            return self.log("同步批次号 · 当前视图没有待补录批次号的记录")
        if not confirm(
            self,
            "同步批次号",
            f"从方果开放接口按订单号和条码只读反查批次号，回填 {len(jobs)} 条记录。\n"
            "不提交审核、不修改订单状态，查不到或匹配到多个批次号的记录保持原状。",
        ):
            return
        self.log(f"同步批次号 · 只读反查 {len(jobs)} 条记录")
        self.worker.queue.put(("sync", jobs, self.key.text().strip()))

    def synced(self, ready, note):
        for job, no in ready:
            self.store.finish(job, no)
        if ready:
            self.log(f"同步批次号 · 已回填 {len(ready)} 条")
        elif not note:
            self.log("同步批次号 · 未匹配到批次号，记录保持原状")
        if note:
            self.log("同步批次号 · " + note)
        self.history()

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
        self.worker.accept = confirm(self, "确认真实审核并建批？", desc)
        self.worker.reply.set()

    def begin(self):
        if self.busy or self.schedule:
            return
        if self.browser is None:
            self.open_factory()
            return
        trigger = self.trigger.currentIndex()
        points = clean(self.times.text()).split(",")
        if trigger == 2 and not all(
            re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v) for v in points
        ):
            return QMessageBox.warning(self, "时间无效", "请使用 09:00,17:00 格式")
        if trigger == 3 and (not self.worker.factory_id or "已登录" not in self.webstate.text()
                             or (self.mode.currentIndex() and not self.key.text().strip())):
            return QMessageBox.warning(self, "班次时间表", "请先登录工厂，真实提交需填写 API Key")
        detail = (f"\n早班满 {self.minimum_orders.value()} 单触发一次，08:30 截止。"
                  "\n09:00 仅 PU 组，10:30、11:30、15:00 正常，13:00、16:00–16:10 正常加 PU 组。"
                  "\nPU 组固定查询 pu防水、镜面皮革、镜面皮革卷材。仅今日有效。"
                  if trigger == 3 else "")
        if self.mode.currentIndex() and not confirm(
            self,
            "开启真实操作",
            self.scope_label.text()
            + "\n将按当前网页日期真实审核并建批，请核对工厂、日期和规则。" + detail,
        ):
            return
        for k, v in [
            ("times", self.times.text()),
            ("interval", self.interval.value()),
            ("urgent", self.urgent.value()),
        ]:
            self.store.put(k, v)
        if trigger:
            self.auto_pending = False
            self.shift_plan = None
            self.worker.pause.clear()
            self.schedule = (trigger, points)
            if trigger == 3:
                self.arm_nodes((self.mode.currentIndex(), self.key.text().strip(), self.worker.factory_id))
            self.last = ""
            self.next = datetime.now()
            self.state.setText("调度中")
            self.log("调度已启动，配置已锁定。请保持程序运行。")
            for c in (
                self.mode,
                self.key,
                self.trigger,
                self.minimum_orders,
                self.interval,
                self.urgent,
                self.times,
            ):
                c.setEnabled(False)
            self.tick()
        else:
            self.start("run")

    def edit_nodes(self):
        if self.busy or self.schedule:
            return self.log("请先等待当前任务结束或停止自定义调度")
        d = QDialog(self)
        d.setWindowTitle("早班后自动模拟 · 本日有效")
        layout = QVBoxLayout(d)
        layout.addWidget(QLabel("每行可填多个时间，如 09:30,13:20。留空不运行。成品自动分组，PU 组单件、多件合批，其余生产按单多件和材质查询。"))
        grid = QGridLayout()
        layout.addLayout(grid)
        controls = []
        for j, title in enumerate(["时间节点", "材质（逗号组合）", "类型"]):
            grid.addWidget(QLabel(title), 0, j)

        def add(values):
            t, m, k = values
            kind = combo(["单件和多件", "单件", "多件", "成品"])
            kind.setCurrentText(k)
            fields = (QLineEdit(t), QLineEdit(m), kind)
            controls.append(fields)
            for j, widget in enumerate(fields):
                grid.addWidget(widget, len(controls), j)
            kind.currentTextChanged.connect(lambda v: fields[1].setEnabled(v != "成品"))
            fields[1].setEnabled(k != "成品")

        for values in self.store.get("nodes", NODE_DEFAULTS):
            add(values)

        def save():
            entries = [[t.text(), m.text(), k.currentText()] for t, m, k in controls]
            try:
                node_schedule(entries)
            except ValueError as ex:
                return QMessageBox.warning(d, "节点配置", str(ex))
            self.store.put("nodes", entries)
            if self.shift_plan:
                self.arm_nodes(self.shift_plan.boot, custom=True)
            d.accept()

        layout.addWidget(QLabel("自定义时间仅覆盖启动模拟。全部留空恢复班次时间表。"))
        row(layout, button("新增一行", lambda: add(["", "", "单件"])), None,
            button("保存节点", save, True))
        d.exec()

    def arm_nodes(self, boot, custom=False):
        now = datetime.now()
        if self.node_day != now.date():
            self.node_day = now.date()
            self.ran_nodes.clear()
        points = node_schedule(self.store.get("nodes", [])) if custom else {}
        plan = ShiftPlan(now, points or shift_schedule(self.rules), boot, self.minimum_orders.value())
        if (boot[0], "早班") in self.ran_nodes:
            plan.probe = None
        for mode, point in self.ran_nodes:
            if mode == boot[0]:
                plan.points.pop(point, None)
        self.shift_plan = plan
        self.log("今日待执行 · " + ("早班检测 " if plan.probe else "")
                 + ("、".join(sorted(plan.points)) or "无后续节点"))

    def tick(self):
        if self.busy or self.worker.pause.is_set():
            return
        plan = self.shift_plan
        if plan:
            due = plan.take(datetime.now())
            if due:
                point, rules = due
                mode = plan.boot[0]
                self.ran_nodes.add((mode, point))
                self.log("班次时间表 · " + point)
                action = "morning" if point == "早班" else ("run" if mode else "node")
                self.start(action, plan.boot, rules)
            elif not plan.points and not plan.probe:
                self.shift_plan = None
                if self.schedule:
                    self.stop()
                    self.state.setText("今日调度结束")
            return
        if not self.schedule:
            return
        kind, points = self.schedule
        now = datetime.now()
        if (kind == 1 and now >= self.next) or (
            kind == 2 and now.strftime("%H:%M") in points and self.last != str(now)[:16]
        ):
            self.last = str(now)[:16]
            self.start("run")

    def start(self, action, boot=None, node_rules=None):
        if self.busy or (self.schedule and action != "run" and boot is None):
            return
        self.auto_pending = False
        if boot is None and action in ("morning", "run"):
            action = shift_action(datetime.now())
        self.action = action
        self.probing = action == "morning" and boot is not None
        if action == "morning" and not self.probing and self.shift_plan:
            self.shift_plan.probe = None
        rules = node_rules or (morning_rules() if action == "morning" else production_rules(self.rules))
        mode, key, factory = boot or (self.mode.currentIndex(), self.key.text().strip(), None)
        if action in ("run", "demo", "morning", "node"):
            self.reset_results(
                ({"morning": "早班 · ", "node": "节点 · "}.get(action, ""))
                + ("示例" if action == "demo" else self.mode.itemText(mode).split(" ·")[0])
                + "  "
                + datetime.now().strftime("%H:%M:%S"), rules
            )
            self.summary.setText("正在查询，表格将逐行更新。")
        self.busy = True
        if self.browser and action in ("run", "morning", "node"):
            self.browser.setEnabled(False)
        self.state.setText("执行中")
        self.worker.stop.clear()
        self.worker.pause.clear()
        self.worker.queue.put(
            (
                action,
                rules, mode, key, self.urgent.value(), factory,
                action == "run" and not self.schedule and boot is None,
                self.shift_plan.minimum if self.probing else 0,
            )
        )

    def pause(self):
        if not (self.busy or self.schedule or self.shift_plan):
            return
        if self.worker.pause.is_set():
            self.worker.pause.clear()
            self.state.setText("已继续")
        else:
            self.worker.pause.set()
            self.state.setText("将在安全点暂停")

    def stop(self):
        self.auto_pending = False
        self.shift_plan = None
        self.schedule = None
        self.worker.stop.set()
        self.worker.pause.clear()
        for c in (
            self.mode,
            self.key,
            self.trigger,
            self.minimum_orders,
            self.interval,
            self.urgent,
            self.times,
        ):
            c.setEnabled(True)
        self.state.setText("正在停止" if self.busy else "已停止")

    def done(self, success):
        if self.browser:
            self.browser.setEnabled(True)
        self.busy = False
        if success and self.probing and self.shift_plan and self.worker.waiting_morning:
            self.ran_nodes.discard((self.shift_plan.boot[0], "早班"))
            self.shift_plan.probe = datetime.now() + timedelta(minutes=1)
        if not success:
            if self.action in ("run", "demo", "morning", "node"):
                for i in range(self.results.rowCount()):
                    if self.results.item(i, 3).text() in ("待查询", "查询中", "核对中"):
                        self.set_result(i, None, "未完成", "任务提前中止")
                    elif self.results.item(i, 3).text() == "已计划":
                        self.results.item(i, 3).setText("未执行")
                self.summary.setText("本轮已中止，已完成的批次保留原状态。请查看异常行和详细日志。")
            self.stop()
            self.log("本轮已停止，请按上方具体提示处理。")
            QApplication.alert(self)
            QApplication.beep()
            self.state.setText("任务中止，请查看日志")
        else:
            self.state.setText("调度中" if self.schedule else "就绪")
        self.next = datetime.now() + timedelta(minutes=self.interval.value())
        self.history()

    def closeEvent(self, event):
        self.stop()
        if self.busy:
            event.ignore()
            self.log("等待当前操作结束后请再关闭。")
            return
        if self.browser:
            self.browser.closed = True
        self.worker.closing.set()
        self.worker.queue.put(None)
        self.worker.wait()
        if self.browser:
            self.browser.dispose()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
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
        win.auto_pending = True
        win.open_factory()
    if "--smoke" in sys.argv:
        win.worker.done.connect(lambda ok: QTimer.singleShot(100, win.close))
        win.start("demo")
    sys.exit(app.exec())
