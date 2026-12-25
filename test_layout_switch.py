from pathlib import Path
from unittest import TestCase
from playwright.sync_api import sync_playwright


class LayoutSwitch(TestCase):
    def test_inline_menu_is_not_the_current_layout(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("await verifySelection(true);", "")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选 0 条
              <label>排版方案：<input type=checkbox checked>
                <span class="el-dropdown" onmouseenter="menu.hidden=false">
                  <span id="current">生产</span>
                  <aside class="el-popover" id="menu">
                    <div>默认方案</div>
                    <div><span>生产</span><i onclick="window.edited=true"></i></div>
                    <div><span>货架成品</span><i onclick="window.edited=true"></i></div>
                    <div>+ 新增方案</div>
                  </aside>
                </span>
              </label><label>菲林排版方案：货架成品</label>
              <script>
              menu.onclick=e=>{
                e.preventDefault();
                document.querySelector('#current').innerText=e.target.innerText;
                menu.hidden=true;
              }
              </script>""")
            for before, target in [("生产", "货架成品"), ("货架成品", "生产"), ("生产", "生产")]:
                result = page.evaluate("(" + source + ")", dict(op="prepare",layout=target))
                self.assertEqual(result, dict(ready=True, before=before, after=target))
                self.assertEqual(page.inner_text("#current"), target)
                self.assertTrue(page.locator("input").is_checked())
                self.assertFalse(page.evaluate("!!window.edited"))
            browser.close()
