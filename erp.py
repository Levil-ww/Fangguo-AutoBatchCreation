import re, time
from playwright.sync_api import sync_playwright
from engine import Item, datetime

URL = "https://fangguo.com/factory/usual/orderReview"
BAD = "作废|锁单|退货|补差价|重做|缺货|缺图|配错素材|印刷原因|退款|取消|异常|冻结|拦截"


from order_rows import parse, date


class ERP:
    context = None

    def __init__(self, path, check):
        self.path = path
        self.check = check
        self.pw = None
        self.report = lambda _: None
        self.stage = "待命"

    def step(self, name):
        self.stage = name
        self.report(name)

    def status(self):
        if not hasattr(self, "p"):
            return "未检测"
        if self.p.is_closed():
            return "浏览器已关闭"
        return self.p.evaluate("""()=> {
          const t=document.body?.innerText||'';
          if(/密码登录|验证码登录|扫码登录|重新登录|登录已失效/.test(t))return '待登录';
          if(t.includes('批次管理') && t.includes('订单审核')){
            if(document.querySelector('input[placeholder="材质/工艺"]') && t.includes('未审核'))return '已登录 · 审核页就绪';
            return '已登录 · 工厂端';
          }
          return '登录未确认';
        }""")

    def diagnosis(self, ex):
        if "Timeout" in str(ex):
            return f"{self.stage} 超时 · {self.status()}。请检查弹窗、筛选区和该选项是否可见。"
        return f"{self.stage} · {str(ex).split('Call log:')[0][:165]}"

    def close(self):
        if self.context:
            self.context.close()
        if self.pw:
            self.pw.stop()

    def login(self):
        self.step("打开订单审核页")
        if not self.pw:
            self.pw = sync_playwright().start()
        if not self.context or not self.context.pages:
            self.context = self.pw.chromium.launch_persistent_context(
                str(self.path),
                channel="msedge",
                headless=False,
                no_viewport=True,
                args=["--start-maximized"],
            )
        self.p = self.context.pages[0]
        self.p.set_default_timeout(5500)
        self.p.bring_to_front()
        self.p.goto(URL, wait_until="domcontentloaded", timeout=30000)

    def text(self, s):
        return self.p.get_by_text(s, exact=True).filter(visible=True)

    def search(self):
        self.check()
        p = self.p
        with p.expect_response(
            lambda res: res.request.resource_type in ("xhr", "fetch") and res.ok,
            timeout=12000,
        ) as resp:
            self.text("搜索").click()
        resp.value.finished()
        p.wait_for_timeout(450)
        p.locator(".el-loading-mask:visible").first.wait_for(state="hidden")

    def option(self, field, name):
        self.step(f"展开{field}，查找「{name}」")
        control = self.p.get_by_placeholder(field, exact=True).first
        box = control.locator("xpath=ancestor::*[contains(@class,'el-cascader ')][1]")
        if box.count():
            (
                box.locator(".el-cascader__search-input:visible").first.click(
                    timeout=1600
                )
                if box.locator(".el-cascader__search-input:visible").count()
                else box.click()
            )
        elif field == "颜色":
            self.p.locator(".el-select:visible").filter(
                has=self.text("颜色")
            ).first.click(timeout=2200)
        else:
            control.click(timeout=2000)
        opt = self.p.locator(
            "[role=option]:visible,.el-cascader-node:visible,.el-select-dropdown__item:visible"
        ).filter(has_text=re.compile(r"^\s*" + re.escape(name) + r"\s*[\d()（）\s]*$"))
        self.step(f"选择{field}「{name}」")
        cb = opt.locator(".el-checkbox")
        if cb.count():
            cb.first.click()
        else:
            opt.click()
        self.p.keyboard.press("Escape")

    def select_today(self):
        p = self.p
        label = self.text("推单日期")
        if not label.count() and not p.locator("input:visible").evaluate_all(
            "els=>els.some(e=>e.value==='推单日期')"
        ):
            raise ValueError("日期类型未确认为推单日期，请检查筛选项")
        editor = p.locator(".el-date-editor:visible, .ant-picker-range:visible")
        if editor.count() == 1:
            editor.locator("input:visible").first.click()
        else:
            dates = p.locator("input:visible")
            ids = dates.evaluate_all(
                r"els=>els.map((e,i)=>/^20\d\d-\d\d-\d\d /.test(e.value)?i:-1).filter(i=>i>=0)"
            )
            if len(ids) != 2:
                raise ValueError("无法定位推单日期范围，请检查页面")
            dates.nth(ids[0]).click()
        today = self.text("今天")
        self.step("点击日期快捷项「今天」")
        today.click()
        try:
            today.wait_for(state="hidden", timeout=1200)
            return
        except Exception:
            pass
        if today.count():
            panel = p.locator(
                ".el-picker-panel:visible,.ant-picker-dropdown:visible"
            ).filter(has=today)
            confirm = (
                panel.get_by_text("确定", exact=True)
                if panel.count() == 1
                else self.text("确定")
            )
            if confirm.count() == 1:
                confirm.click()
            today.wait_for(state="hidden", timeout=2500)

    def confirm_today(self, timeout=5):
        day = str(datetime.now().date())
        expected = [day + " 00:00:00", day + " 23:59:59"]
        until = time.monotonic() + timeout
        consecutive = 0
        while True:
            self.check()
            inputs = self.p.locator(
                ".el-date-editor:visible input:visible, .ant-picker-range:visible input:visible"
            )
            if not inputs.count():
                inputs = self.p.locator("input:visible")
            values = inputs.evaluate_all("els=>els.map(e=>e.value)")
            times = []
            for v in values:
                times.extend(
                    re.findall(
                        r"20\d\d-\d\d-\d\d \d\d:\d\d:\d\d",
                        re.sub(r"\s+", " ", v.replace("/", "-").replace("T", " ")),
                    )
                )
            consecutive = consecutive + 1 if times == expected else 0
            if consecutive >= 3:
                return
            if time.monotonic() >= until:
                actual = " 至 ".join(times[:4]) or "未读到完整日期时间"
                raise ValueError(
                    f"推单日期未确认，页面显示 {actual}，应为 {day} 00:00:00 至 23:59:59。已停止，未提交本次查询。"
                )
            self.p.wait_for_timeout(150)

    def filter_available(self, r):
        self.empty_reason = ""
        for column, field, choices in [
            ("材质", "材质/工艺", r.materials),
            ("颜色", "颜色", r.colors),
        ]:
            self.step(f"核对可选{column}")
            wanted = choices.split(",")
            try:
                data = self.grid()
            except ValueError as ex:
                if "分页" not in str(ex) and "跨页" not in str(ex):
                    raise
                self.report("列表跨页，继续使用页面筛选，不据此判定无订单")
                data = None
            if data is not None:
                if any(not d.get(column) for d in data):
                    raise ValueError(f"列表{column}数据不完整，无法确认结果")
                available = {d[column] for d in data}
                selected = [x for x in wanted if x in available]
                if not selected:
                    # Recheck negative results once after the page finishes rendering.
                    if hasattr(self, "p"):
                        self.p.wait_for_timeout(500)
                    if self.grid() != data:
                        raise ValueError("筛选结果仍在变化，请重查")
                    self.empty_reason = (
                        f"当前 {len(data)} 条结果无{column}「{choices}」，可选{column}：{'、'.join(sorted(available))}"
                        if data
                        else "上一步搜索返回 0 条订单"
                    )
                    return False
                wanted = selected
            for value in wanted:
                self.option(field, value)
            self.step(f"按{column}搜索")
            self.search()
        return True

    def query(self, r, api_rows=None):
        self.check()
        self.login()
        p = self.p
        try:
            p.get_by_placeholder("材质/工艺", exact=True).first.wait_for()
        except Exception:
            raise RuntimeError("请在独立 Edge 登录工厂端，确认订单审核展开且可见")
        self.step("选择未审核")
        self.text("未审核").first.click()
        self.step("打开推单日期范围")
        self.select_today()
        self.confirm_today()
        self.step(f"已核实 {datetime.now().date()} 全天 · 选择正常单及{r.reason}")
        labels = p.locator("label:visible").filter(
            has_text=re.compile(
                r"^\s*(正常单|单件|多件|成品|退货|补差价|作废/锁单)\s*[(（]"
            )
        )
        found = set()
        for label in labels.all():
            name = re.split("[（(]", label.inner_text())[0].strip()
            found.add(name)
            if label.locator("input").is_checked() != (name in ("正常单", r.reason)):
                label.click()
        if not {"正常单", r.reason} <= found:
            raise ValueError("挂起原因控件无法确认")
        self.step("按挂起原因搜索")
        self.search()
        if not self.filter_available(r):
            self.counts = (0, 0)
            self.report(self.empty_reason)
            return []
        self.step("读取订单明细")
        data = self.grid()
        self.counts = (len({d["订单号"] for d in data}), len({d["条码"] for d in data}))
        self.step(f"网页命中 {len(data)} 条，核对订单字段")
        if data:
            orders = {d["订单号"] for d in data}
            self.report(
                f"网页汇总 · {len(orders)} 单 / {len(set(d['条码'] for d in data))} 个条码"
            )
        items = parse(data, r.reason, api_rows)
        if any(not r.matches(x) for x in items):
            raise ValueError("筛选结果与规则不一致")
        return items

    def grid(self):
        p = self.p
        total = re.search(
            r"全部结果\s*[(（]\s*(\d+)\s*条", p.locator("body").inner_text()
        )
        if not total:
            raise ValueError("找不到结果总数")
        n = int(total[1])
        if not n:
            return []
        virtual = p.locator(".order-review-table-wrap .vue-recycle-scroller:visible")
        if virtual.count() == 1:
            headers = [
                h.strip()
                for h in virtual.locator(
                    ".virtual-table-row-th .virtual-table-row-td"
                ).all_inner_texts()
            ]
            self.rows = virtual.locator(".virtual-table-row-tr")
            collected = {}
            virtual.evaluate("e=>e.scrollTop=0")
            for _ in range(160):
                self.check()
                p.wait_for_timeout(175)
                cells = self.rows.evaluate_all(
                    """rs=>rs.filter(r=>r.closest('.vue-recycle-scroller__item-view')?.getBoundingClientRect().bottom>0).map(r=>Array.from(r.children,c=>c.innerText.trim()))"""
                )
                for c in cells:
                    if len(c) != len(headers):
                        continue
                    d = dict(zip(headers, [re.sub(r"\s+", "", v) for v in c]))
                    if not d.get("序号", "").isdigit():
                        continue
                    i = int(d["序号"])
                    if not 1 <= i <= n:
                        continue
                    if i in collected and collected[i] != d:
                        raise ValueError("滚动期间数据发生变化，请重查")
                    collected[i] = d
                if len(collected) == n:
                    break
                if not virtual.evaluate(
                    "e=>{let y=e.scrollTop;e.scrollTop+=Math.max(60,e.clientHeight*0.55);return e.scrollTop>y}"
                ):
                    break
            virtual.evaluate("e=>e.scrollTop=0")
            if len(collected) != n:
                raise ValueError(
                    f"网页共 {n} 条，仅读取 {len(collected)} 条，请检查分页"
                )
            return [collected[k] for k in sorted(collected)]
        self.table = (
            p.locator(".el-table:visible")
            .filter(has_text="推送时间")
            .filter(has_text="条码")
        )
        heads = self.table.locator(".el-table__header-wrapper th").all_inner_texts()
        self.rows = self.table.locator(".el-table__body-wrapper tbody tr.el-table__row")
        cells = self.rows.evaluate_all(
            "rs=>rs.map(r=>Array.from(r.cells,c=>c.innerText.trim()))"
        )
        if len(cells) != n or any(len(c) > len(heads) for c in cells):
            raise ValueError("订单跨页或表格不完整，请细分规则或增加每页条数")
        return [
            dict(zip([h.strip() for h in heads], [re.sub(r"\s+", "", v) for v in c]))
            for c in cells
        ]

    def prepare(self, r, b, api_rows=None):
        fresh = self.query(r, api_rows)
        codes = {x.code for x in b}
        if set(x for x in fresh if x.code in codes) != set(b):
            raise ValueError("订单已变化")
        p = self.p
        if p.locator(".order-review-table-wrap .vue-recycle-scroller:visible").count():
            if self.rows.locator(
                ".virtual-table-row-td:nth-child(7)"
            ).all_inner_texts() != [x.code for x in fresh]:
                raise ValueError("虚拟表格行序无法完整核实，停止勾选")
        layout = p.locator("label:visible").filter(has_text=re.compile(r"^\s*排版方案"))
        if not layout.locator("input").is_checked():
            layout.click()
        if r.layout not in layout.inner_text():
            layout.locator(".el-dropdown").click()
            self.text(r.layout).click()
        if r.layout not in layout.inner_text():
            raise ValueError("排版方案不符")
        for i, x in enumerate(fresh):
            self.check()
            if x.code in codes:
                self.rows.nth(i).locator("label.el-checkbox").first.click()
        after = parse(self.grid(), r.reason, api_rows)
        selected = [
            x
            for i, x in enumerate(after)
            if self.rows.nth(i).locator("input[type=checkbox]").first.is_checked()
        ]
        if (
            set(selected) != set(b)
            or len(selected) != len(b)
            or not re.search(
                r"已选\s*" + str(len(b)) + r"\s*条", p.locator("body").inner_text()
            )
        ):
            raise ValueError("勾选明细或总数不符")

    def submit(self, b, key=None):
        self.check()
        self.p.get_by_role("button", name="审核并生成批次", exact=True).click(
            timeout=3500
        )
        if key:
            import api

            self.p.wait_for_timeout(2000)
            no = api.verify(b, api.fetch(key, datetime.now(), self.check, True))
            self.text("批次管理").first.click()
            self.p.get_by_placeholder("条码/批次号", exact=True).fill(no)
            self.search()
            self.text(no).first.wait_for()
            return no
        msg = (
            self.p.get_by_text(re.compile(r"批次号[：: ]+\d+"))
            .filter(visible=True)
            .first.inner_text(timeout=12000)
        )
        no = re.search(r"批次号[：: ]+(\d+)", msg)[1]
        self.text("批次管理").first.click()
        self.p.get_by_placeholder("条码/批次号", exact=True).fill(no)
        self.search()
        row = self.p.locator("tr:visible").filter(has=self.text(no))
        row.get_by_text("展开", exact=True).click()
        for x in b:
            self.text(x.code).first.wait_for()
        return no
