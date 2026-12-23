import json, time, uuid
from pathlib import Path
from PySide6.QtCore import QTimer, QUrl, Slot
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage

URL = "https://fangguo.com/factory/usual/orderReview"


class Browser(QWebEngineView):
    def __init__(self, root, parent):
        super().__init__(parent)
        self.storage = QWebEngineProfile("Factory", self)
        self.storage.setPersistentStoragePath(str(root / "FactoryWeb"))
        self.storage.setCachePath(str(root / "FactoryCache"))
        self.storage.setPersistentCookiesPolicy(
            QWebEngineProfile.ForcePersistentCookies
        )
        self.setPage(QWebEnginePage(self.storage, self))
        self.setZoomFactor(0.8)
        self.script = (
            Path(__file__).with_name("factory.js").read_text(encoding="utf-8-sig")
        )
        self.loaded = False
        self.closed = False
        self.seq = 0
        self.loadStarted.connect(self.loading)
        self.loadFinished.connect(self.finished)

    def loading(self):
        self.seq += 1
        self.loaded = False

    def finished(self, ok):
        self.loaded = ok

    @Slot(object)
    def request(self, packet):
        cmd, answer = packet

        def error(msg):
            answer.put({"error": msg})

        if self.closed:
            return error("窗口已关闭")
        url = self.url()
        if (
            url.scheme() != "https"
            or url.host() != "fangguo.com"
            or url.path() != "/factory/usual/orderReview"
        ):
            return error("请在「方果 ERP」内登录并进入订单审核")
        if not self.loaded:
            return error("审核页面加载中")
        key = "fg" + uuid.uuid4().hex
        seq = self.seq

        def poll():
            if self.closed or seq != self.seq:
                return error("审核页已切换，请重新确认")
            if time.time() * 1000 > cmd["expires"]:
                return error("内置网页响应超时")
            self.page().runJavaScript(f"globalThis.{key} || ''", 1, receive)

        def receive(value):
            if self.closed or seq != self.seq:
                return error("审核页已切换")
            if not value:
                QTimer.singleShot(100, poll)
                return
            self.page().runJavaScript(f"delete globalThis.{key}", 1)
            try:
                answer.put(json.loads(value))
            except ValueError:
                error("网页结果无效")

        self.page().runJavaScript(
            "("
            + self.script
            + ")("
            + json.dumps(cmd)
            + ").then(x=>globalThis."
            + key
            + "=JSON.stringify(x)).catch(()=>globalThis."
            + key
            + "=JSON.stringify({error:'页面操作失败'}));void 0",
            1,
        )
        QTimer.singleShot(60, poll)

    def dispose(self):
        self.page().deleteLater()
        self.storage.deleteLater()
