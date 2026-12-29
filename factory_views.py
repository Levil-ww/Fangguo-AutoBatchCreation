"""Read-only auxiliary factory views sharing the signed-in WebEngine profile."""
import json
import time
from pathlib import Path
from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView


class FactoryViews:
    def __init__(self, owner):
        self.owner = owner
        self.views = {}
        self.busy = False

    def close(self):
        for view in self.views.values():
            view.deleteLater()
        self.views.clear()

    def sync_batches(self, factory, day, callback):
        """Use a fresh read-only page; leave the review page and lookup queue alone."""
        if "today" in self.views:
            return callback({"error": "批次同步正在进行"})
        view = QWebEngineView(self.owner.window())
        view.setWindowFlag(Qt.Window, True)
        view.setAttribute(Qt.WA_DontShowOnScreen)
        view.resize(1900, 1000)
        view.setPage(QWebEnginePage(self.owner.storage, view))
        view.setZoomFactor(0.8)
        self.views["today"] = view
        cmd = dict(op="batchList", auto=True, factory=factory, day=day,
                   expires=int(time.time()*1000)+90000)
        timer = QTimer(view)
        generation = 0

        def finish(result):
            if self.views.get("today") is not view:
                return
            timer.stop()
            self.views.pop("today")
            view.deleteLater()
            if not self.owner.closed:
                callback(result)

        def receive(value):
            if not value:
                return
            try:
                result = json.loads(value)
                if not isinstance(result, dict):
                    raise ValueError
            except (ValueError, TypeError):
                return finish({"error": "批次查询结果无效"})
            finish(result)

        def poll():
            if time.time()*1000 >= cmd["expires"]:
                return finish({"error": "批次管理查询超时"})
            view.page().runJavaScript("globalThis.fgTodayResult || ''", 1, receive)

        def loaded(ok):
            nonlocal generation
            url = view.url()
            if not ok or url.scheme() != "https" or url.host() != "fangguo.com" or not url.path().startswith("/factory/"):
                return finish({"error": "后台批次管理未加载，请确认方果登录状态"})
            generation += 1
            if generation > 2:
                return finish({"error": "批次管理页面反复跳转"})
            view.page().runJavaScript(
                "globalThis.fgTodayResult='';Promise.resolve((" + self.owner.script + ")(" +
                json.dumps(cmd) + ")).then(r=>globalThis.fgTodayResult=JSON.stringify(r));void 0", 1)

        timer.timeout.connect(poll)
        view.loadFinished.connect(loaded)
        view.show()
        timer.start(250)
        view.load(QUrl("https://fangguo.com/factory/usual/orderReview"))

    def request(self, cmd, answer):
        if self.busy:
            return answer.put({"error": "工厂端仍在查询"})
        kind = cmd["kind"]
        path = "orderList" if kind == "orders" else "barcode"
        url = QUrl("https://fangguo.com/factory/usual/" + path)
        if path not in self.views:
            view = QWebEngineView(self.owner.window())
            view.setWindowFlag(Qt.Window, True)
            view.setAttribute(Qt.WA_DontShowOnScreen)
            view.resize(1600, 920)
            view.setPage(QWebEnginePage(self.owner.storage, view))
            script = QWebEngineScript()
            script.setInjectionPoint(QWebEngineScript.DocumentCreation)
            script.setWorldId(0)
            try:
                script.setSourceCode(Path(__file__).with_name("factory_lookup.js").read_text(encoding="utf-8-sig"))
            except OSError:
                view.deleteLater()
                return answer.put({"error": "缺少工厂查询脚本，请检查安装目录"})
            view.page().scripts().insert(script)
            self.views[path] = view
            view.show()
            view.load(url)
        view = self.views[path]
        self.busy = True
        seq = self.owner.seq
        started = False
        done = False

        def finish(result):
            nonlocal done
            if done:
                return
            done = True
            self.busy = False
            if "error" in result and path in self.views:
                self.views.pop(path).deleteLater()
            answer.put(result)

        def poll():
            if done or self.owner.closed:
                return
            if seq != self.owner.seq or time.time()*1000 >= cmd["expires"] - 500:
                return finish({"error": "工厂端查询超时或审核页已切换"})
            if view.url() != url:
                if started:
                    return finish({"error": "工厂端查询页已切换，请检查登录"})
                return QTimer.singleShot(200, poll)
            view.page().runJavaScript("window.fgResult || ''" if started else
                                     "Boolean(window.fgReady?.())", 0, receive)

        def receive(value):
            nonlocal started
            if done or self.owner.closed:
                return
            if not value:
                return QTimer.singleShot(150, poll)
            if view.url() != url or seq != self.owner.seq:
                return finish({"error": "工厂端页面已变化"})
            if not started:
                started = True
                view.page().runJavaScript(
                    "window.fgResult='';window.fgRead(" + json.dumps(cmd) +
                    ").then(r=>window.fgResult=JSON.stringify(r)).catch(e=>window.fgResult="
                    "JSON.stringify({error:e.message}));void 0", 0)
                return QTimer.singleShot(150, poll)
            try:
                result = json.loads(value)
                if not isinstance(result, dict) or not isinstance(result.get("rows", []), list):
                    raise ValueError
            except (ValueError, TypeError):
                return finish({"error": "工厂端查询结果无效"})
            view.page().runJavaScript("delete window.fgResult", 0)
            finish(result)

        poll()
