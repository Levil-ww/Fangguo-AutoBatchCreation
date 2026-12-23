from unittest import TestCase
from playwright.sync_api import sync_playwright
from erp import ERP


class Status(TestCase):
    def test_state(self):
        with sync_playwright() as p:
            b = p.chromium.launch(channel="msedge")
            e = ERP(None, lambda: None)
            e.p = b.new_page()
            e.p.set_content("<button>密码登录</button>")
            self.assertIn("待登录", e.status())
            e.p.set_content(
                '<div>批次管理</div><div>订单审核</div><input placeholder="材质/工艺"><button>未审核</button>'
            )
            self.assertIn("已登录", e.status())
            e.p.set_default_timeout(100)
            try:
                e.option("材质/工艺", "双面格")
            except Exception as ex:
                self.assertIn("双面格", e.diagnosis(ex))
            else:
                self.fail()
            e.p.close()
            self.assertIn("关闭", e.status())
            b.close()
