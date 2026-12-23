from unittest import TestCase
from datetime import date
from playwright.sync_api import sync_playwright
from engine import Rule
from erp import ERP


class DateTest(TestCase):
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
