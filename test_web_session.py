import threading
import unittest
from connected import ConnectedERP


class SessionTest(unittest.TestCase):
    def session(self, *responses):
        replies = iter(responses)
        def dispatch(packet):
            packet[1].put(next(replies))
        return ConnectedERP(lambda: None, lambda _: None, dispatch, threading.Event())

    def test_navigation_is_not_logout(self):
        erp = self.session({"error": "工厂端查询页已切换，请检查登录"})
        self.assertEqual(erp.status(), "网页待确认")

    def test_explicit_logout(self):
        self.assertEqual(self.session({"error": "登录已失效"}).status(), "待登录")

    def test_loading_recovers(self):
        erp = self.session({"error": "审核页面加载中"},
                           {"factory": "123", "dates": ["2026-12-28 00:00:00", "2026-12-28 23:59:59"]})
        self.assertIn("已登录", erp.status())
