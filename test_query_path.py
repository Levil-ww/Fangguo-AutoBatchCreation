from unittest import TestCase
from unittest.mock import Mock
from connected import ConnectedERP, ConnectionLost
from test_split import NOW, PROD, FIN, RULES


class QueryPath(TestCase):
    def setUp(self):
        self.erp = ConnectedERP(Mock(), Mock(), Mock(), Mock())
        self.erp.period = NOW.replace(hour=0), NOW

    def test_query_does_not_depend_on_separate_status_requests(self):
        def call(op, **kwargs):
            if op == "status":
                raise ConnectionLost("内置页面未响应")
            return dict(rows=[FIN])
        self.erp.call = Mock(side_effect=call)
        self.assertTrue(self.erp.query(RULES[1])[0].ok)
        self.erp.call.assert_called_once()

    def test_preview_uses_partner_read_and_prepare_refreshes(self):
        self.erp.ensure_scope = Mock()
        def call(op, **kwargs):
            if op == "prepare":
                return dict(ready=True, before="生产", after="货架成品")
            return dict(rows=[FIN if kwargs["rule"]["reason"] == "成品" else PROD])
        self.erp.call = Mock(side_effect=call)
        self.erp.query(RULES[0], preview=True)
        found = self.erp.query(RULES[1], preview=True)
        self.assertEqual(self.erp.call.call_count, 2)
        self.assertTrue(found[0].ok)
        self.erp.prepare(RULES[1], found, None)
        self.assertEqual([c.args[0] for c in self.erp.call.call_args_list], ["query","query","query","prepare"])

    def test_batch_page_only_allows_session_checks(self):
        import queue
        from unittest.mock import patch
        from embedded import Browser, QUrl
        browser = Mock(closed=False, loaded=True, seq=1, script="function check(){}")
        browser.url.return_value = QUrl("https://fangguo.com/factory/usual/batches")
        result = queue.Queue()
        js = browser.page().runJavaScript
        with patch("embedded.QTimer.singleShot"):
            for op in ("status", "reviewToday"):
                Browser.request(browser, (dict(op=op), result))
                script, _, callback = js.call_args.args
                self.assertIn('"op": "status"', script)
                callback('{"factory":"123","reviewReady":false}')
                self.assertFalse(result.get_nowait()["reviewReady"])
            Browser.request(browser, (dict(op="submit", allowSubmit=True), result))
            self.assertTrue(result.get_nowait()["notClicked"])
            self.assertEqual(js.call_count, 2)

    def test_read_only_retry_and_navigation(self):
        import time, queue
        from unittest.mock import patch
        from embedded import Browser, URL, QUrl
        for changed in (False, True):
            browser = Mock(closed=False, loaded=True, seq=1, script="function check(){}")
            browser.url.return_value = QUrl(URL)
            result = queue.Queue()
            with patch("embedded.QTimer.singleShot") as timer:
                Browser.request(browser, (dict(op="status", expires=time.time()*1000 + 7000), result))
                js = browser.page().runJavaScript
                callback = js.call_args.args[-1]
                timer.call_args.args[1]()
                self.assertEqual(js.call_count, 2)
                if changed:
                    browser.seq += 1
                js.call_args.args[-1]('{"factory":"123"}')
                callback('{"factory":"456"}')
                self.assertEqual(result.qsize(), 1)
                self.assertEqual(result.get(), {"error":"审核页已切换"} if changed else {"factory":"123"})

    def test_finished_cache_expires(self):
        from unittest.mock import patch
        self.erp.ensure_scope = Mock()
        self.erp.call = Mock(return_value=dict(rows=[FIN]))
        self.erp.preview_finished = (1, dict(rows=[]))
        with patch("connected.time.monotonic",return_value=32):
            found = self.erp.query(RULES[1], preview=True)
        self.assertTrue(found[0].ok)
        self.erp.call.assert_called_once()
