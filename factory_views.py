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
