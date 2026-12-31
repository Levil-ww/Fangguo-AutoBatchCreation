import json, time, uuid
from datetime import datetime, timedelta
from pathlib import Path
from PySide6.QtCore import QTimer, QUrl, Slot, QRect
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
from factory_views import FactoryViews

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
        self.factory_views = FactoryViews(self)
        self.can_commit = lambda: False
        self.stop_requested = lambda: False
        self.seq = 0
        self.review_retry_at = datetime.min
        self.review_attempts = 0
        self.loadStarted.connect(self.loading)
        self.loadFinished.connect(self.finished)

    def loading(self):
        self.seq += 1
        self.loaded = False
        self.review_retry_at = datetime.min
        self.review_attempts = 0

    def finished(self, ok):
        self.loaded = ok

    def return_from_batches(self):
        """Only leave a confirmed batch list, via the ERP's own review tab."""
        if self.closed or not self.loaded or self.url().path() == QUrl(URL).path():
            return
        self.page().runJavaScript("""
          (()=>{
            if(location.origin!=='https://fangguo.com'||!location.pathname.startsWith('/factory/'))return;
            const body=document.body.innerText;
            if(!body.includes('按批次展示')||!body.includes('按日期展示'))return;
            const tabs=[...document.querySelectorAll('a,li,button,span,div')].filter(e=>
              e.getClientRects().length&&e.innerText.trim()==='订单审核'&&!e.querySelector('a,li,button,span,div'));
            tabs[0]?.click();
          })()
        """, 1)

    def refresh_frame(self):
        # Qt pauses animation frames on hidden tabs. The virtual table needs
        # a paint after scrolling even while the results tab is in front.
        if not self.isVisible() or self.window().isMinimized():
            self.page().setVisible(True)
            self.grab(QRect(0, 0, 1, 1))

    @Slot(object)
    def request(self, packet):
        cmd, answer = packet

        rendering = cmd["op"] != "status"

        def restore():
            if rendering and not self.closed and not self.isVisible():
                self.page().setVisible(False)

        def error(msg):
            restore()
            # 这里只处理最终点击授权前的失败。授权后的回调单独处理。
            answer.put({"error": msg, "notClicked": True} if cmd["op"] == "submit" else {"error": msg})

        if self.closed:
            return error("窗口已关闭")
        url = self.url()
        if (
            url.scheme() != "https"
            or url.host() != "fangguo.com"
            or url.path() != "/factory/usual/orderReview"
        ):
            if (url.scheme() == "https" and url.host() == "fangguo.com"
                    and url.path().rstrip("/").lower().endswith("/login")):
                return error("登录已失效")
            if (cmd["op"] not in ("status", "reviewToday") or url.scheme() != "https"
                    or url.host() != "fangguo.com" or not url.path().startswith("/factory/")):
                return error("请返回方果订单审核页")
            # Never initialize review dates on another business page.
            cmd = dict(cmd, op="status")
            rendering = False
        if not self.loaded:
            return error("审核页面加载中")
        if cmd["op"] == "factoryLookup":
            return self.factory_views.request(cmd, answer)
        seq = self.seq
        if not rendering:
            # Read-only checks return directly. A hidden renderer gets one
            # wake-up within the original deadline if the callback stalls.
            script = "JSON.stringify((" + self.script + ")(" + json.dumps(cmd) + "))"
            pending = True

            def status_ready(value):
                nonlocal pending
                if not pending:
                    return
                pending = False
                if self.closed or seq != self.seq:
                    return error("审核页已切换")
                if value is None:
                    return error("审核页状态未响应，已重试一次")
                try:
                    value = json.loads(value)
                except (TypeError, ValueError):
                    return error("审核页状态读取失败")
                if not isinstance(value, dict):
                    return error("审核页状态读取失败")
                restore()
                answer.put(value)

            def retry_status():
                nonlocal rendering
                if not pending or self.closed or seq != self.seq or time.time() * 1000 >= cmd["expires"]:
                    return
                rendering = True
                self.refresh_frame()
                self.page().runJavaScript(script, 1, status_ready)
                QTimer.singleShot(4600, lambda: status_ready(None) if pending else None)

            self.page().runJavaScript(script, 1, status_ready)
            QTimer.singleShot(1800, retry_status)
            return
        key = "fg" + uuid.uuid4().hex
        self.refresh_frame()
        if cmd["op"] == "submit":
            cmd = dict(cmd, commitKey=key + "Commit")
        elif cmd["op"] in ("query", "matchShops", "prepare"):
            cmd = dict(cmd, stopKey=key + "Stop")

        def poll():
            if self.closed or seq != self.seq:
                return error("审核页已切换，请重新确认")
            if time.time() * 1000 > cmd["expires"]:
                return error("内置网页响应超时")
            self.refresh_frame()
            cancel = ""
            if "stopKey" in cmd and self.stop_requested():
                cancel = f"globalThis.{key}Stop=true;"
            self.page().runJavaScript(cancel + f"globalThis.{key} || ''", 1, receive)

        def receive(value):
            if self.closed or seq != self.seq:
                return error("审核页已切换")
            if not value:
                QTimer.singleShot(100, poll)
                return
            self.page().runJavaScript(f"delete globalThis.{key}Stop;delete globalThis.{key}", 1)
            try:
                result = json.loads(value)
            except (TypeError, ValueError):
                return error("网页结果无效")
            if not isinstance(result, dict):
                return error("网页结果无效")
            if cmd["op"] == "reviewToday":
                day = cmd["day"]
                if not result.get("error") and result.get("dates") == [day+" 00:00:00", day+" 23:59:59"]:
                    self.review_retry_at = datetime.min
                    self.review_attempts = 0
                elif result.get("error","").startswith(("未找到推单日期", "未能自动选择", "推单日期已回退")):
                    self.review_attempts += 1
                    if self.review_attempts >= 3:
                        self.review_retry_at = datetime.now() + timedelta(minutes=1)
                    self.window().log(f"推单日期自动定位第 {self.review_attempts} 次失败 · {result['error']}")
            if cmd["op"] == "submit" and result.get("awaitingCommit"):
                token = cmd["commitKey"]
                if not self.can_commit():
                    self.page().runJavaScript(f"delete globalThis.{token}", 1)
                    restore()
                    answer.put({"notClicked": True, "reason": "已停止或暂停"})
                    return
                # 此后点击可能已经发生。回调丢失或结果不明必须保持锁定。
                def committed(reply):
                    restore()
                    try:
                        result = json.loads(reply)
                    except (TypeError, ValueError):
                        result = None
                    if not isinstance(result, dict) or (result.get("clicked") is True) == (result.get("notClicked") is True):
                        result = {"commitUnknown": True}
                    answer.put(result)
                self.page().runJavaScript(
                    f"JSON.stringify(globalThis.{token} ? globalThis.{token}() : "
                    "({notClicked:true,reason:'提交授权已失效'}))", 1, committed)
                return
            if cmd["op"] == "submit" and "error" in result:
                result["notClicked"] = True
            restore()
            answer.put(result)

        self.page().runJavaScript(
            "Promise.resolve(("
            + self.script
            + ")("
            + json.dumps(cmd)
            + ")).then(x=>globalThis."
            + key
            + "=JSON.stringify(x)).catch(()=>globalThis."
            + key
            + "=JSON.stringify({error:'页面操作失败'}));void 0",
            1,
        )
        QTimer.singleShot(60, poll)

    def dispose(self):
        self.factory_views.close()
        self.page().deleteLater()
        self.storage.deleteLater()
