from unittest import TestCase
from datetime import date
from pathlib import Path
from playwright.sync_api import sync_playwright
from engine import Rule
from erp import ERP


class DateTest(TestCase):
    def test_business_page_session(self):
        source = Path("factory.js").read_text(encoding="utf8")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html",
                body='<meta charset="utf-8">方果(10732) 批次管理 订单审核 按批次展示'))
            page.goto("https://fangguo.com/factory/usual/batches")
            def status():
                return page.evaluate("(" + source + ")", dict(op="status"))
            self.assertEqual(status(), dict(factory="10732", reviewReady=False))
            page.set_content("批次管理")
            self.assertIn("error", status())
            page.set_content("方果(10732) 批次管理 订单审核 登录已失效")
            self.assertEqual(status(), dict(error="登录已失效"))
            browser.close()

    def test_embedded_today_and_manual_range(self):
        source = Path("factory.js").read_text(encoding="utf8")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
                <meta charset="utf-8">方果(10732) 批次管理 订单审核 已选0条
                <div>推单日期<div class="el-date-editor">
                <input id="start" onmousedown="setTimeout(()=>panel.hidden=false,550)" value="2026-12-23 00:00:00">
                <input id="end" value="2026-12-29 12:00:00"></div></div>
                <div class="el-picker-panel" id="panel" hidden>
                <button onclick="start.value='2026-12-29 00:00:00';end.value='2026-12-29 23:59:59';panel.hidden=true">今天</button>
                <button onclick="throw Error('无需确认')">确定</button></div>
                """))
            page.goto("https://fangguo.com/factory/usual/orderReview")
            cmd = dict(op="reviewToday", day="2026-12-29", expires=page.evaluate("Date.now()+7000"))
            result = page.evaluate("(" + source + ")", cmd)
            self.assertEqual(result, dict(factory="10732", dateChecked=True,
                dates=["2026-12-29 00:00:00", "2026-12-29 23:59:59"]))
            page.fill("#start", "2026-12-23 00:00:00")
            state = page.evaluate("(" + source + ")", dict(op="status"))
            self.assertEqual(state["dates"][0], "2026-12-23 00:00:00")
            # Qt 启动时网页未获焦，关联面板已挂载但不可见，另一个面板也有“今天”。
            page.evaluate("""()=>{
                start.blur();
                start.onmousedown=null;
                start.setAttribute('aria-controls','panel');
                panel.hidden=true;
                panel.querySelector('button').className='el-picker-panel__shortcut';
                document.body.insertAdjacentHTML('afterbegin',
                    '<div hidden class="el-picker-panel"><button class="el-picker-panel__shortcut">今天</button></div>');
            }""")
            cmd["expires"] = page.evaluate("Date.now()+7000")
            self.assertEqual(page.evaluate("(" + source + ")", cmd), result)
            self.assertTrue(page.is_hidden("#panel"))
            browser.close()

    def test_restore_today_after_erp_resets_range_while_idle(self):
        from main import Window
        from unittest.mock import Mock, patch
        from datetime import datetime, timedelta
        w = Mock(busy=False, schedule=None, bound_scope=None)
        w.keep_today.isChecked.return_value = True
        w.browser.review_retry_at = datetime.min
        w.observed_scope.return_value = None
        def request():
            Window.request_web(w, ({"op": "status"}, None))
            return w.browser.request.call_args.args[0][0]
        w.schedule = 2
        self.assertEqual(request()["op"], "status")
        w.schedule = None
        w.busy = True
        self.assertEqual(request()["op"], "status")
        w.busy = False
        cmd = request()
        self.assertEqual(cmd["op"], "reviewToday")
        day = cmd["day"]
        w.observed_scope.return_value = ("10732", (day+" 00:00:00", day+" 23:59:59"))
        self.assertEqual(request()["op"], "status")
        self.assertTrue(Window.check_review_date(w, w.observed_scope()))
        start = date.fromisoformat(day) - timedelta(days=6)
        w.observed_scope.return_value = ("10732", (f"{start} 00:00:00", day+" 23:59:59"))
        self.assertEqual(request()["op"], "reviewToday")
        with patch("main.QMessageBox.warning") as warning:
            self.assertFalse(Window.check_review_date(w, w.observed_scope()))
            warning.assert_called_once()
        w.browser.review_retry_at = datetime.now() + timedelta(minutes=1)
        self.assertEqual(request()["op"], "status")
        w.browser.review_retry_at = datetime.min
        w.bound_scope = w.observed_scope()
        self.assertEqual(request()["op"], "status")
        w.bound_scope = None
        w.keep_today.isChecked.return_value = False
        self.assertEqual(request()["op"], "status")
        self.assertTrue(Window.check_review_date(w, w.observed_scope()))

    def test_change(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            e = ERP(None, lambda: None)
            e.login = lambda: None
            e.p = browser.new_page()
            d = str(date.today())
            e.p.set_content(
                f"""<input placeholder="材质/工艺"><button>未审核</button>
            <span>推单日期</span><button>近1天</button>
            <div class="el-picker-panel" id="panel" hidden><button onclick="setTimeout(()=>a.value='{d} 00:00:00',300)">今天</button><button onclick="panel.hidden=true">确定</button></div>
            <div class="el-date-editor"><input id="a" onclick="panel.hidden=false" value="2020-01-01 00:00:00"><input value="{d} 23:59:59"></div>
            <label><input type=checkbox checked>正常单(0)</label><label><input type=checkbox>单件(1)</label>"""
            )
            e.search = lambda: None
            e.option = lambda *_: None
            e.grid = lambda: []
            self.assertEqual(e.query(Rule()), [])
            self.assertEqual(e.p.locator("#a").input_value(), d + " 00:00:00")
            self.assertFalse(e.p.locator("#panel").is_visible())
            e.p.locator("#a").fill("2020-01-01 00:00:00")
            with self.assertRaisesRegex(ValueError, "2020-01-01"):
                e.confirm_today(timeout=0.1)
            browser.close()
