from pathlib import Path
from unittest import TestCase
from playwright.sync_api import sync_playwright


class LayoutSwitch(TestCase):
    def test_css_module_dropdown_rows(self):
        """站点自绘下拉：div.drop-down___hash 里的 p 行，既非 el-popper 也不是 li。"""
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("await verifySelection(true);", "")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选 0 条
              <div class="flex items-center h-[32px] rounded border border-gray-300 px-[11px]">
                <label class="el-checkbox el-checkbox--large is-checked"><span class="el-checkbox__input is-checked">
                  <input class="el-checkbox__original" type="checkbox" checked value="排版方案：">
                  <span class="el-checkbox__inner"></span></span>
                  <span class="el-checkbox__label">排版方案：</span></label>
                <div id="trigger" class="flex-1 h-full flex items-center text-[#a8abb2] cursor-pointer" tabindex="-1">
                  <p id="value" class="flex-1 truncate max-w-[116px]">生产</p>
                  <i class="el-icon"><svg viewBox="0 0 1024 1024"></svg></i>
                  <div id="menu" class="drop-down___i920D" style="display:none">
                    <div class="el-scrollbar"><div class="el-scrollbar__view">
                      <p class="border-b border-[#e2e8f0] py-[2px] cursor-pointer" onclick="event.stopPropagation();menu.style.display='none';window.edited=true">
                        <span class="el-text !text-xs">默认方案</span>
                        <button type="button" class="ml-2" aria-label="编辑默认方案"><i class="el-icon"></i></button></p>
                      <p class="border-b border-[#e2e8f0] py-[2px] cursor-pointer" onclick="event.stopPropagation();value.innerText=this.innerText;menu.style.display='none'">生产</p>
                      <p class="border-b border-[#e2e8f0] py-[2px] cursor-pointer" onclick="event.stopPropagation();value.innerText=this.innerText;menu.style.display='none'">货架成品</p>
                      <p class="py-[2px] cursor-pointer">+ 新增方案</p>
                    </div></div>
                  </div>
                </div>
              </div>
              <script>trigger.onclick=()=>menu.style.display=menu.style.display==="none"?"block":"none"</script>""")
            for before, target in [("生产", "货架成品"), ("货架成品", "生产"), ("生产", "生产")]:
                result = page.evaluate("(" + source + ")", dict(op="prepare", layout=target))
                self.assertEqual(result, dict(ready=True, before=before, after=target))
                self.assertEqual(page.inner_text("#value"), target)
                self.assertTrue(page.locator("input").is_checked())
                self.assertFalse(page.evaluate("!!window.edited"))
            browser.close()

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
