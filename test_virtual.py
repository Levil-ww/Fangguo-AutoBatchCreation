from pathlib import Path
from unittest import TestCase
from playwright.sync_api import sync_playwright


class VirtualRows(TestCase):
    def test_mixed_missing_materials_skips_unfiltered_rows(self):
        source = Path("factory.js").read_text(encoding="utf8").replace(
            "    const current=info();", "    return; const current=info();")
        source = source.replace("  async function read(){",
                                "  async function read(){window.reads++; return [];")
        source = source.replace("setTimeout(resolve,ms)", "setTimeout(resolve,0)")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选0条 全部结果(137条)
                <button>未审核</button>
                <label><input type="checkbox">正常单(0)</label>
                <label><input type="checkbox">单件(52)</label>
                <label><input type="checkbox">多件(85)</label>
                <div class="el-cascader"><input placeholder="材质/工艺"></div>
                <div><div class="el-cascader-menu">
                  <div class="el-cascader-node">双面格</div>
                </div></div>
                <button onclick="searches++;this.className='el-button is-loading';
                    setTimeout(()=>this.className='',0)">搜索</button>
                <script>window.reads=window.searches=0</script>""")
            rule = dict(reason="单件和多件", node=True, materials="镜面皮革,镜面皮革卷材,pu防水")
            result = page.evaluate("(" + source + ")", dict(op="query", rule=rule))
            self.assertEqual(result.get("rows"), [], result)
            self.assertIn("材质无匹配项", result["note"])
            self.assertEqual(page.evaluate("[searches,reads]"), [2, 0])
            browser.close()

    def test_shop_filter_restores_review_list(self):
        source = Path("factory.js").read_text(encoding="utf8").replace(
            "    const current=info();", "    return; const current=info();")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选0条 <div id="total"></div>
            <div class="el-cascader"><input placeholder="选择店铺" onclick="panel.hidden=false">
            <div id="tag"></div></div>
            <div id="panel" hidden>
            <div class="el-cascader-menu"><div class="el-cascader-node" aria-expanded="true">
            <span class="el-cascader-node__label">淘宝</span></div></div>
            <div class="el-cascader-menu"><div class="el-cascader-node">
            <input class="el-checkbox" type="checkbox" id="choice">
            <span class="el-cascader-node__label">黑白之恋旗舰店</span></div></div></div>
            <button id="submitSearch">搜索</button>
            <div class="order-review-table-wrap"><div class="vue-recycle-scroller">
            <div class="virtual-table-row-th"></div><div id="data"></div></div></div>
            <script>
            document.body.onmousedown=()=>panel.hidden=true;
            choice.onchange=()=>tag.innerHTML=choice.checked?
                '<span class="el-tag">黑白之恋旗舰店<button class="el-tag__close" onclick="choice.click()">×</button></span>':'';
            const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态'];
            document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
            function paint(){
              const rows=choice.checked?['B']:['A','B'];
              total.innerText='全部结果('+rows.length+'条)';
              data.innerHTML=rows.map((id,i)=>'<div class="virtual-table-row-tr">'+cols.map(c=>
                '<span>'+(c==='序号'?i+1:id)+'</span>').join('')+'</div>').join('');
            }
            paint();
            submitSearch.onclick=()=>{
              submitSearch.className='el-button is-loading';
              setTimeout(()=>{paint();submitSearch.className=''},80);
            };
            </script>""")
            js = "(" + source + ")"
            paths = ["淘宝/黑白之恋旗舰店"]
            self.assertEqual(page.evaluate(js, dict(op="shops")), dict(shops=paths))
            baseline = [dict.fromkeys(["推送时间","订单号","条码","材质","颜色","审核状态","挂起状态"], x)
                        for x in ("A","B")]
            self.assertEqual(page.evaluate(js, dict(op="matchShops", shops=paths, baseline=baseline)),
                             dict(codes=["B"]))
            self.assertFalse(page.is_checked("#choice"))
            self.assertEqual(page.locator(".virtual-table-row-tr").count(), 2)
            # 店铺菜单滚动时复用同一行，目标店铺不在首屏。
            page.evaluate("""()=>{
              const menu=document.querySelectorAll('.el-cascader-menu')[1];
              const label=menu.querySelector('.el-cascader-node__label');
              menu.style='height:40px;overflow-y:auto';
              menu.firstElementChild.style.height='80px';
              menu.onscroll=()=>label.textContent=menu.scrollTop>=35?'黑白之恋旗舰店':'甲店';
              menu.onscroll();
            }""")
            self.assertEqual(page.evaluate(js, dict(op="shops")), dict(shops=["淘宝/甲店", *paths]))
            page.evaluate("document.querySelectorAll('.el-cascader-menu')[1].scrollTop=0")
            self.assertEqual(page.evaluate(js, dict(op="matchShops", shops=paths, baseline=baseline)),
                             dict(codes=["B"]))
            self.assertFalse(page.is_checked("#choice"))
            self.assertIn("未找到", page.evaluate(js, dict(op="matchShops", shops=["淘宝/不存在"],
                                                        baseline=baseline))["error"])
            page.evaluate("choice.addEventListener('change',()=>window.stopTest=true,{once:true})")
            stopped = page.evaluate(js, dict(op="matchShops", shops=paths, baseline=baseline, stopKey="stopTest"))
            self.assertEqual(stopped, {"error":"已停止"})
            self.assertFalse(page.is_checked("#choice"))
            self.assertEqual(page.locator(".virtual-table-row-tr").count(), 2)
            browser.close()

    def test_blank_second_row_after_query(self):
        source = Path("factory.js").read_text(encoding="utf8").replace(
            "  async function run(){", "  async function run(){return {rows:await read()};"
        ).replace("    const current=info();", "    return; const current=info();")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<div>全部结果(10条)</div>
            <div class="order-review-table-wrap"><div class="vue-recycle-scroller">
            <div class="virtual-table-row-th"></div><div id="data"></div></div></div>
            <script>
            const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态','图号'];
            document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
            function paint(blank){
              document.querySelector('#data').innerHTML=Array.from({length:10},(_,i)=>
                i===1&&blank?'<div style="height:24px"></div>':
                '<div class="virtual-table-row-tr">'+cols.map(c=>'<span>'+(c==='图号'?'塞纳时光;80x140<br>CM裁剪有图李艳玲':i+1)+'</span>').join('')+'</div>').join('');
            }
            paint(true);
            window.addEventListener('resize',()=>paint(false));
            </script>""")
            result = page.evaluate("("+source+")", dict(op="query"))
            self.assertIn("rows", result)
            self.assertEqual([int(r["序号"]) for r in result["rows"]], list(range(1,11)))
            self.assertEqual(result["rows"][1]["图号"], "塞纳时光;80x140CM裁剪有图李艳玲")
            browser.close()

    def test_search_retry_and_stale_material_list(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace(',"搜索未响应");', ',"搜索未响应",300);')
        source = source.replace("return {catalog,rows:await read()};", "return {catalog,rows:[]};")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选0条 全部结果(51条)
                <div class="el-cascader"><input placeholder="材质/工艺">
                  <input class="el-cascader__search-input" value="镜面" onclick="menu.hidden=false">
                  <span class="el-tag">镜面皮革<button class="el-tag__close" onclick="this.parentElement.remove()">x</button></span>
                </div>
                <button>未审核</button><label><input type="checkbox">正常单(1)</label>
                <label><input type="checkbox" checked>单件(51)</label>
                <button id="search">搜索</button>
                <div><div id="menu" hidden class="el-cascader-menu">
                  <button class="el-cascader-node" onclick="window.picked=this.innerText">镜面皮革</button>
                </div></div>
                <script>
                window.calls=0;
                document.body.onmousedown=()=>menu.hidden=true;
                search.onclick=()=>{
                  calls++;
                  if(calls===1||window.ignore)return;
                  search.className='el-button is-loading';
                  setTimeout(()=>{
                    search.className='';
                    if(calls===3)menu.firstElementChild.innerText='双面格';
                  },90);
                };
                </script>""")
            args = dict(op="query", rule=dict(node=True,reason="单件",materials="双面格",colors=""))
            result = page.evaluate("("+source+")",args)
            self.assertEqual(result.get("catalog",{}).get("materials"), ["双面格"], result)
            self.assertEqual(page.evaluate("[calls,picked]"),[4,"双面格"])
            self.assertEqual(page.locator(".el-tag").count(),0)
            self.assertEqual(page.locator(".el-cascader__search-input").input_value(),"")
            page.evaluate("window.ignore=true;calls=0")
            self.assertIn("搜索未响应",page.evaluate("("+source+")",args)["error"])
            self.assertEqual(page.evaluate("calls"),2)
            browser.close()

    def test_mixed_status_during_scroll(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("  async function run(){", "  async function run(){return {rows:await snapshot()};")
        source = source.replace("    const current=info();", "    return; const current=info();")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<div>全部结果(2条)</div>
            <div class="order-review-table-wrap"><div class="vue-recycle-scroller" style="height:150px;overflow:auto">
            <div class="virtual-table-row-th"></div><div id="data" style="height:600px"></div></div></div>
            <script>
            const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态','单多','商品类型'];
            document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
            const root=document.querySelector('.vue-recycle-scroller');
            function paint(){
              const row=(n,status)=>'<div style="position:absolute;top:100px" class="virtual-table-row-tr">'+
                [n,'时间','订单'+n,'16103245930'+n,window.mat,'定制','未审核',status,window.kind,window.product||'半成品']
                .map(v=>'<span>'+v+'</span>').join('')+'</div>';
              document.querySelector('#data').innerHTML=row(1,root.scrollTop?window.after:(window.initial||'多件单件'))+
                (root.scrollTop?row(2,window.kind):'');
            }
            root.onscroll=paint;
            </script>""")
            for material, kind, after in [("pu防水","单件","单件"), ("镜面皮革","多件","多件"),
                                          ("镜面皮革卷材","单件","多件"), ("双面格","单件","单件")]:
                with self.subTest(material=material):
                    page.evaluate("([m,k,a])=>{window.mat=m;window.kind=k;window.after=a;root.scrollTop=0;paint()}",
                                  [material,kind,after])
                    result = page.evaluate("(" + source + ")", dict(op="read"))
                    if after == kind and material != "双面格":
                        self.assertIn("rows", result)
                        self.assertEqual([r["挂起状态"] for r in result["rows"]], [kind,kind])
                    else:
                        self.assertIn("挂起状态", result["error"])
            for product, initial, after, expected in [
                    ("成品","多件成品","成品","成品"),("成品","成品","多件成品","成品"),
                    ("半成品","多件成品","多件","多件"),("半成品","多件成品","成品",None)]:
                page.evaluate("""([p,i,a])=>{window.product=p;window.initial=i;window.after=a;
                              window.kind='多件';root.scrollTop=0;paint()}""",[product,initial,after])
                result = page.evaluate("(" + source + ")", dict(op="read"))
                if expected:
                    self.assertEqual(result["rows"][0]["挂起状态"],expected)
                else:
                    self.assertIn("挂起状态", result["error"])
            browser.close()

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
                    '  async function run(){',
                    '  async function run(){if(cmd.op==="read")return {rows:await read()};',
                ).replace(
                    "    const current=info();", "    return; const current=info();"
                )
                + ")"
            )
            result = page.evaluate(js, dict(op="read"))
            self.assertEqual(
                [int(row["序号"]) for row in result["rows"]], list(range(1, 41))
            )
            page.evaluate("window.permanent=true;paint()")
            failure = page.evaluate(js, dict(op="read"))
            self.assertIn("缺少序号 5", failure["error"])
            page.evaluate("""() => {
              window.permanent=false;
              document.body.insertAdjacentHTML('afterbegin',
                '<div><label>排版方案<input type="checkbox"></label><span class="el-select__wrapper" onclick="this.nextElementSibling.hidden=false">默认方案</span><li hidden class="el-select-dropdown__item" onclick="this.previousElementSibling.innerText=this.innerText;this.hidden=true">生产</li></div><div id="sel">已选 0 条</div>');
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
            # Simulate a changed material on an overlapping virtual row after the first click.
            page.evaluate("""() => {
              const original=paint;
              window.changed=true;
              paint=()=>{
                original();
                if(window.changed && document.querySelector('#sel').innerText!=='已选 0 条')
                  for(const el of document.querySelectorAll('.virtual-table-row-tr'))
                    if(el.children[0].innerText==='6')el.children[4].innerText='变化';
              };
            }""")
            failed = page.evaluate(js, args)
            self.assertIn("材质", failed["error"])
            self.assertIn("已撤销", failed["error"])
            self.assertEqual(page.locator("#sel").inner_text(), "已选 0 条")
            page.evaluate("window.changed=false;root.onscroll()")
            # One stale read recovers before the second sample.
            transient = js.replace("const previous=map.get(k);", """
                const previous=map.get(k);
                if(previous && k===6 && !window.flicker){
                  window.flicker=true;
                  d.材质='短暂刷新';
                }
            """)
            self.assertTrue(page.evaluate(transient, args)["ready"])
            self.assertTrue(page.evaluate("window.flicker"))
            verify = js.replace("await verifySelection(true)", "await verifySelection(false)").replace(
                'if(selected()!==0)fail("已有勾选，请核实");', "")
            self.assertTrue(page.evaluate(verify, args)["ready"])
            # A menu containing the desired option must not authorize a submit.
            page.evaluate("""() => {
                const control=document.querySelector('.el-select__wrapper');
                control.innerHTML='<span>货架成品</span><aside class="el-popover"><span>生产</span></aside>';
                document.body.insertAdjacentHTML('afterbegin','<button onclick="this.remove()">审核并生成批次</button>');
            }""")
            denied = page.evaluate(js, dict(args, op="submit", allowSubmit=True))
            self.assertIn("排版方案不一致", denied["error"])
            self.assertEqual(page.locator("button").count(), 1)
            page.evaluate("document.querySelector('.el-select__wrapper').innerText='生产'")
            args["codes"][1] = "10"
            self.assertIn("不一致", page.evaluate(verify, args)["error"])
            browser.close()

    def test_mixed_kind_checkboxes(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("    if(cmd.rule.finished_kind){",
                                '    return all("label").filter(e=>e.querySelector("input").checked).map(text); if(cmd.rule.finished_kind){')
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            for a,b in [(1,2),(0,2),(1,0),(0,0)]:
                page.set_content(f"""已选0条<div class="el-cascader"><input placeholder="材质/工艺"></div>
                    <button>未审核</button><label><input type="checkbox" checked>正常单(1)</label>
                    <label><input type="checkbox">单件({a})</label>
                    <label><input type="checkbox">多件({b})</label>""")
                args = dict(op="query", rule=dict(node=True, reason="单件和多件"))
                result = page.evaluate("(" + source + ")", args)
                if not a and not b:
                    self.assertEqual(result["rows"], [])
                else:
                    self.assertEqual(result, [f"{k}({n})" for k,n in [("单件",a),("多件",b)] if n])
            browser.close()

    def test_normal_query_color_cleanup(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("    await resetMaterial();", "    await resetMaterial(); return true;")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选0条<div class="el-cascader"><input placeholder="材质/工艺"></div>
                <div id="old" data-fg-auto-standard="1"><span class="el-tag">标准<button
                  class="el-tag__close" onclick="this.parentElement.remove()"></button></span></div>
                <div id="manual"><span class="el-tag">定制</span></div>""")
            for reason in ("单件", "多件", "成品"):
                args = dict(op="query", rule=dict(node=True, reason=reason))
                self.assertEqual(page.evaluate("(" + source + ")", args), True)
                self.assertEqual(page.inner_text("#old"), "")
                self.assertEqual(page.inner_text("#manual"), "定制")
            browser.close()

    def test_morning_multi_clears_color(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("    await resetMaterial();", "    await resetMaterial(); return true;")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            for previous in ("标准", "定制"):
                page.set_content(f"""已选0条<div class="el-cascader"><input placeholder="材质/工艺"></div>
                    <div class="el-select"><input placeholder="颜色"><span class="el-tag">{previous}
                    <button class="el-tag__close" onclick="this.parentElement.remove()"></button></span></div>""")
                args = dict(op="query", rule=dict(morning=True, reason="多件", colors=""))
                self.assertEqual(page.evaluate("(" + source + ")", args), True)
                self.assertEqual(page.locator(".el-tag").count(), 0)
            browser.close()

    def test_layout_popup(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("await verifySelection(true);", "")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            for layout in ("生产", "货架成品"):
                page.set_content(f"""已选 0 条<div><button onclick="this.remove()">审核并生成批次</button>
                    <label>排版方案：<input type="checkbox" checked>
                    <span class="el-dropdown" onmouseenter="document.querySelector('aside').hidden=false">默认方案</span>
                    </label></div>
                    <aside class="el-popper" hidden><div onclick="document.querySelector('span').innerText=this.innerText;this.parentElement.hidden=true">
                    <span>UV:{layout}</span></div></aside>""")
                result = page.evaluate("(" + source + ")", dict(op="prepare", layout=layout))
                self.assertTrue(result.get("ready"), result)
                self.assertEqual(page.locator("button").count(), 1)
            browser.close()

    def test_layout_next_to_label(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("await verifySelection(true);", "")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选 0 条<div>
                <button onclick="this.remove()">审核并生成批次</button>
                <label><input type="checkbox" checked>排版方案：</label>
                <button aria-haspopup="menu" onclick="document.querySelector('aside').hidden=false">生产</button>
                <label>菲林排版方案：货架成品</label></div>
                <aside hidden class="el-popper" onclick="document.querySelector('[aria-haspopup]').innerText=event.target.innerText;this.hidden=true">
                <li>UV:货架成品</li><li>UV:生产</li></aside>""")
            for layout in ("生产", "货架成品", "生产"):
                result = page.evaluate("(" + source + ")", dict(op="prepare",layout=layout))
                self.assertTrue(result.get("ready"), result)
                self.assertEqual(page.inner_text("[aria-haspopup]").removeprefix("UV:"),layout)
                self.assertTrue(page.locator("aside").is_hidden())
                self.assertEqual(page.locator("button").count(),2)
            browser.close()

    def test_layout_arrow_and_press(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("await verifySelection(true);", "")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""已选 0 条<div>
                <button onclick="this.remove()">审核并生成批次</button>
                <label><input type="checkbox" checked>排版方案：<span id="value">生产</span></label>
                <i class="el-icon-arrow-down" onmousedown="document.querySelector('aside').hidden=false">⌄</i>
                <label>菲林排版方案：<span>货架成品</span></label></div>
                <aside hidden class="el-popper"><li onclick="document.querySelector('#value').innerText=this.innerText;this.parentElement.hidden=true">UV:货架成品</li></aside>""")
            result = page.evaluate("(" + source + ")", dict(op="prepare",layout="货架成品"))
            self.assertTrue(result.get("ready"), result)
            self.assertEqual(page.inner_text("#value"), "UV:货架成品")
            self.assertTrue(page.locator("input").is_checked())
            self.assertEqual(page.locator("button").count(),1)
            browser.close()

    def test_expand_page(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace('async function run(){',
                                'async function run(){if(cmd.op==="read"){await expandPage();return true;}')
        source = source.replace("    const current=info();", "    return; const current=info();")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""全部结果(244条)<div class="el-pagination__sizes">
                <div class="el-select" onclick="document.querySelector('li').hidden=false">200条/页</div>
                <li hidden class="el-select-dropdown__item" onclick="this.previousElementSibling.innerText=this.innerText;this.hidden=true">500条/页</li></div>""")
            self.assertEqual(page.evaluate("(" + source + ")", dict(op="read")), True)
            self.assertEqual(page.inner_text(".el-select"), "500条/页")
            browser.close()

    def test_single_finished_composite_status(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace("  async function run(){", "  async function run(){return {rows:await snapshot()};")
        source = source.replace("    const current=info();", "    return; const current=info();")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<div>全部结果(2条)</div>
            <div class="order-review-table-wrap"><div class="vue-recycle-scroller" style="height:150px;overflow:auto">
            <div class="virtual-table-row-th"></div><div id="data" style="height:600px"></div></div></div>
            <script>
            const cols=['序号','推送时间','订单号','条码','材质','颜色','审核状态','挂起状态','单多','商品类型'];
            document.querySelector('.virtual-table-row-th').innerHTML=cols.map(c=>'<span class="virtual-table-row-td">'+c+'</span>').join('');
            const root=document.querySelector('.vue-recycle-scroller');
            function paint(){
              const row=(n,status)=>'<div style="position:absolute;top:100px" class="virtual-table-row-tr">'+
                [n,'时间','订单'+n,'16135552070'+n,window.mat,'定制','未审核',status,window.kind,window.product]
                .map(v=>'<span>'+v+'</span>').join('')+'</div>';
              document.querySelector('#data').innerHTML=row(1,root.scrollTop?window.after:window.initial)+
                (root.scrollTop?row(2,window.repeat):'');
            }
            root.onscroll=paint;
            </script>""")
            for product, kind, initial, after, repeat, expected in [
                    ("半成品","单件","成品单件","单件","单件","单件"),
                    ("半成品","单件","成品单件","成品单件","单件","单件"),
                    ("半成品","单件","单件成品","单件成品","单件","单件"),
                    ("成品","单件","成品单件","成品","成品","成品"),
                    ("成品","单件","成品单件","成品单件","成品","成品"),
                    ("半成品","多件","成品单件","成品单件","成品单件","成品单件")]:
                with self.subTest(product=product,initial=initial,after=after):
                    page.evaluate("""([p,k,i,a,r])=>{window.product=p;window.kind=k;window.initial=i;
                                  window.after=a;window.repeat=r;root.scrollTop=0;paint()}""",
                                  [product,kind,initial,after,repeat])
                    result = page.evaluate("(" + source + ")", dict(op="read"))
                    self.assertIn("rows", result)
                    self.assertEqual([r["挂起状态"] for r in result["rows"]], [expected,expected])
            browser.close()

    def test_selection_counter_settles(self):
        source = Path("factory.js").read_text(encoding="utf8")
        source = source.replace(
            "  async function run(){",
            '  async function run(){if(cmd.op==="clear"){await ensureNoSelection("请先取消页面上的订单勾选");'
            "return {clear:true};}")
        source = source.replace("    const current=info();", "    return; const current=info();")
        source = source.replace("const end=Date.now()+4000;", "const end=Date.now()+600;")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<div id="bar"></div>""")
            args = dict(op="clear")
            page.evaluate("bar.innerText='已选 0 条'")
            self.assertEqual(page.evaluate("(" + source + ")", args), {"clear": True})
            # 审核后列表异步刷新：先读不到已选条数，随后归零
            page.evaluate("""()=>{bar.innerText='';setTimeout(()=>bar.innerText='已选 0 条',200)}""")
            self.assertEqual(page.evaluate("(" + source + ")", args), {"clear": True})
            # 真实残留勾选仍中止，提示沿用原文案
            page.evaluate("bar.innerText='已选 3 条'")
            self.assertEqual(page.evaluate("(" + source + ")", args).get("error"), "请先取消页面上的订单勾选")
            # 一直读不到已选条数时明确报未就绪，不说成有勾选
            page.evaluate("bar.innerText=''")
            self.assertIn("无法读取已选条数", page.evaluate("(" + source + ")", args).get("error", ""))
            browser.close()

    def test_background_embedded_table(self):
        import subprocess
        import sys
        for size in (22, 30, 37):
            with self.subTest(size=size):
                subprocess.run([sys.executable, str(Path(__file__).with_name("qt_scroll_check.py")),
                                str(size)], check=True, timeout=30, capture_output=True)
