from pathlib import Path
from unittest import TestCase
from playwright.sync_api import sync_playwright


class VirtualRows(TestCase):
    def test_recover_and_fail_closed(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<div>全部结果(40条)</div>
            <div class="order-review-table-wrap"><div class="vue-recycle-scroller" style="height:200px;overflow:auto">
            <div class="virtual-table-row-th"></div><div id="data" style="height:1000px"></div></div></div>
            <script>
            const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态'];
            document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
            const root=document.querySelector('.vue-recycle-scroller');
            let recovered=false;
            function paint(){
              if(root.scrollTop>700)recovered=true;
              let rows='';
              for(let i=1;i<=40;i++){
                if(i===5&&(!recovered||window.permanent))continue;
                if(Math.abs(i*25-root.scrollTop-100)>150)continue;
                rows+='<div style="position:absolute;top:100px" class="virtual-table-row-tr">'+cols.map(c=>'<span>'+i+'</span>').join('')+'</div>';
              }
              document.querySelector('#data').innerHTML=rows;
            }
            root.onscroll=paint;paint()
            </script>""")
            source = Path("factory.js").read_text(encoding="utf8")
            js = (
                "("
                + source.replace(
                    '    if(cmd.op==="status")return info();',
                    '    if(cmd.op==="status")return {rows:await read()};',
                ).replace(
                    "    const current=info();", "    return; const current=info();"
                )
                + ")"
            )
            result = page.evaluate(js, dict(op="status"))
            self.assertEqual(
                [int(row["序号"]) for row in result["rows"]], list(range(1, 41))
            )
            page.evaluate("window.permanent=true;paint()")
            failure = page.evaluate(js, dict(op="status"))
            self.assertIn("缺少序号 5", failure["error"])
            page.evaluate("""() => {
              window.permanent=false;
              document.body.insertAdjacentHTML('afterbegin',
                '<div>排版方案 生产<label>排版方案<input type="checkbox" checked></label></div><div id="sel">已选 0 条</div>');
              const picked=new Set();
              const draw=()=>{
                paint();
                for(const row of document.querySelectorAll(".virtual-table-row-tr")){
                  const id=row.children[3].textContent;
                  row.insertAdjacentHTML("beforeend",'<label class="el-checkbox"><input type="checkbox"></label>');
                  const box=row.querySelector("input");
                  box.checked=picked.has(id);
                  box.onchange=()=>{
                    if(box.checked)picked.add(id);else picked.delete(id);
                    document.querySelector("#sel").innerText="已选 "+picked.size+" 条";
                  };
                }
              };
              root.onscroll=draw;draw();
            }""")
            args = dict(op="prepare", codes=["1","9","24","40"], layout="生产")
            self.assertEqual(page.evaluate(js, args), {"ready": True})
            verify = js.replace("await verifySelection(true)", "await verifySelection(false)").replace(
                'if(selected()!==0)fail("已有勾选，请核实");', "")
            self.assertEqual(page.evaluate(verify, args), {"ready": True})
            args["codes"][1] = "10"
            self.assertIn("不一致", page.evaluate(verify, args)["error"])
            browser.close()

    def test_background_embedded_table(self):
        import subprocess
        import sys
        for size in (22, 30, 37):
            with self.subTest(size=size):
                subprocess.run([sys.executable, str(Path(__file__).with_name("qt_scroll_check.py")),
                                str(size)], check=True, timeout=30, capture_output=True)
