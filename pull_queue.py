from weakref import proxy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox
from image_pull import eligible, inspect_tool, submit


class PullQueue:
    """Only the UI thread writes state. Persist the in-flight batch before sending Enter."""
    refresh_interval = timedelta(minutes=1)

    def __init__(self, window):
        self.window = proxy(window)
        self.view = window.overview
        self.store = window.store
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = self.active = None
        self.sync_consumed = True
        self.enabled = self.ready = False
        self.timer = QTimer(window)
        self.timer.timeout.connect(self.tick)
        self.view.pull.clicked.connect(self.toggle)

    def status(self, text):
        self.view.pull_status.setText(text)
        self.view.pull_status.show()

    def stop(self, reason="已关闭自动拉图"):
        self.enabled = self.ready = False
        self.timer.stop()
        self.view.pull.setEnabled(True)
        self.view.pull.setText("开启自动拉图")
        self.status(reason)
        self.window.log(reason)

    def toggle(self):
        if self.enabled:
            if not self.active:
                return self.stop()
            # Keep consuming the outstanding submit/progress result, never
            # prepare a second batch once the operator has stopped dispatch.
            self.enabled = self.ready = False
            self.view.pull.setEnabled(False)
            self.view.pull.setText("等待当前批次完成")
            self.status(f"自动拉图已关闭 · 仅跟踪 {self.active['no']}，不再提交新批次")
            self.timer.start(500)
            return
        if self.future and not self.future.done():
            return self.status("正在等待上次拉图操作结束")
        self.factory = self.window.worker.factory_id
        self.day = str(datetime.now().date())
        if (not self.factory or self.window.batch_running or not any(
                status in self.window.webstate.text() for status in ("已登录", "网页待确认"))):
            return self.status("请先登录方果并等待批次同步结束")
        self.row = {}
        self.key = f"pull:{self.day}:{self.factory}"
        self.records = self.store.get(self.key, {})
        self.active = self.store.get("pull_active", None)
        self.view.pull.setEnabled(False)
        self.status("正在检查方果拉图工具…")
        self.run(inspect_tool, self.confirm)
        self.timer.start(1500)

    def confirm(self, target):
        self.timer.stop()
        self.view.pull.setEnabled(True)
        self.target = target
        if self.active:
            no = self.active["no"]
            same = self.active["key"] == self.key and self.active["target"] == target
            choice = QMessageBox.question(self.view, "核对上次拉图",
                f"批次 {no} 尚未确认完成。请核对工具日志和图片目录。\n"
                "是 = 已人工核实完成，标记并跳过。\n"
                + ("否 = 继续检查原批次，不重复扫码。\n" if same else "")
                + "取消 = 保持暂停。",
                QMessageBox.Yes | QMessageBox.Cancel | (QMessageBox.No if same else QMessageBox.NoButton),
                QMessageBox.Cancel)
            if choice == QMessageBox.Cancel:
                return self.stop("等待人工核实上次拉图")
            if choice == QMessageBox.No:
                self.active["start"] = datetime.now().timestamp()
        if self.active and choice == QMessageBox.Yes:
            records = self.store.get(self.active["key"], {})
            records[no] = "人工确认"
            self.store.put(self.active["key"], records)
            self.store.put("pull_active", None)
            self.records = self.store.get(self.key, {})
            self.active = None
        if QMessageBox.question(self.view, "开启今日自动拉图",
                f"{target[1]}\n保存主路径  {target[2]}\n工厂 {self.factory} · {self.day}\n"
                "请确认账号匹配、工具空闲且无人手动扫码。将处理今天所有套图齐全的生产批次，"
                "包含人工批次，不受列表筛选限制。检测到部分或全部印刷的批次，补图后也会跳过。"
                "已有足量图片的目录会跳过。切换页面后继续运行。是否开启？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return self.stop("未开启自动拉图")
        self.enabled = True
        self.ready = False
        self.view.pull.setText("关闭自动拉图")
        self.status("自动拉图已开启，等待 ERP 同步")
        self.timer.start(500 if self.active else 2000)
        self.window.sync_batch_list(True)

    def run(self, fn, callback, *args):
        self.callback = callback
        self.future = self.pool.submit(fn, *args)

    def record(self, no, text):
        if self.records.get(no) != text:
            self.records[no] = text
            self.store.put(self.key, self.records)
            self.view.reload()
        title = "自动拉图" if self.enabled else "已关闭自动拉图 · 仅跟踪当前批次"
        self.status(f"{title} · {no} · {text}")

    def tick(self):
        try:
            if self.enabled and (self.factory != self.window.worker.factory_id or self.day != str(datetime.now().date())):
                return self.stop("日期或工厂已变更，请重新开启自动拉图")
            if self.enabled and self.active and self.window.batch_last <= datetime.now() - self.refresh_interval:
                self.window.sync_batch_list()
            if self.future:
                if not self.future.done():
                    return
                future, self.future = self.future, None
                self.callback(future.result())
                return
            if self.active:
                self.run(inspect_tool, self.progress, self.active, self.target)
                return
            if self.enabled:
                self.window.sync_batch_list()
                self.advance()
        except Exception as ex:
            self.view.pull.setEnabled(True)
            current = self.active["no"] if self.active else getattr(self, "row", {}).get("no", "")
            self.stop(f"自动拉图暂停 · {current} · {ex}")

    def can_advance(self):
        if not self.enabled or not self.ready or self.window.batch_running:
            return False
        state = self.window.webstate.text()
        if "已登录" in state:
            return True
        # The order review tab may be unavailable while the independent
        # batch page still confirms the same factory and today's progress.
        return ("网页待确认" in state and self.factory == self.window.worker.factory_id
                and timedelta() <= datetime.now() - self.window.batch_last < self.refresh_interval)

    def fresh_sync(self):
        return timedelta() <= datetime.now() - self.window.batch_last < timedelta(seconds=10)

    def advance(self):
        if not self.can_advance():
            return self.status("自动拉图等待 ERP 同步或登录")
        snapshot = self.store.get("latest_batch_list", {})
        if snapshot.get("factory") != self.factory or snapshot.get("day") != self.day:
            return
        for row in eligible(snapshot["rows"]):
            no = row["no"]
            if no in self.records:
                continue
            # A full ERP query can authorize at most one scan, including the startup query.
            if self.sync_consumed or not self.fresh_sync():
                self.status(f"自动拉图 · 正在复核 {no} 的总数、套图和印刷")
                self.window.sync_batch_list(True)
                return
            self.sync_consumed = True
            self.row = row
            self.run(inspect_tool, self.prepare, None, self.target, no)
            return
        self.status("自动拉图已开启 · 等待套图齐全的生产批次")

    def prepare(self, result):
        count, offset = result
        no, total = self.row["no"], self.row["total"]
        if not self.can_advance() or not self.sync_consumed or not self.fresh_sync():
            return
        if self.row not in self.store.get("latest_batch_list", {}).get("rows", []):
            return
        if count is not None:
            if count != total:
                raise ValueError(f"{no} 已有目录 {count}/{total}，请核对后再开启")
            return self.record(no, f"已有图 {count}/{total}")
        self.active = dict(key=self.key, target=self.target, no=no, total=total,
                           offset=offset, start=datetime.now().timestamp())
        self.store.put("pull_active", self.active)
        self.record(no, f"提交中 0/{total}")
        self.timer.start(500)
        self.run(submit, self.submitted, self.target, no, offset)

    def submitted(self, _):
        self.run(inspect_tool, self.progress, self.active, self.target)

    def progress(self, result):
        count, ok = result
        no, total = self.active["no"], self.active["total"]
        self.record(no, ("已完成" if ok else "拉图中") + f" {count}/{total}")
        if ok:
            self.sync_consumed = True
            self.store.put("pull_active", None)
            self.active = None
            if not self.enabled:
                self.stop(f"自动拉图已关闭 · {no} 已完成 {count}/{total}，未提交下一批")
            else:
                self.timer.start(2000)
        elif count > total or datetime.now().timestamp() - self.active["start"] > 900:
            raise ValueError(f"{no} 数量异常或超过 15 分钟，请核对拉图工具和目录")
