import time, queue
from dataclasses import asdict, fields, replace
from datetime import datetime
from order_rows import parse, gaps, incomplete_orders, product_code_from_row
from engine import Rule, MIXED_KIND, matches_split
import api
import factory_lookup


class PendingVerification(ValueError):
    """已发起审核，但无法确认整批结果。"""


class NotSubmitted(InterruptedError):
    """仅在可以确认没有点击审核时使用。"""


class ConnectionLost(RuntimeError):
    pass


class IncompleteList(ValueError):
    """查询阶段重复缺行，尚未开始勾选。"""


class OrderChanged(ValueError):
    """勾选前复查发现的差异，按整单暂缓。"""

    def __init__(self, message, orders=()):
        super().__init__(message)
        self.orders = frozenset(orders)


class FilterError(ValueError):
    """复查时未能确认筛选结果，不能据此判断订单已变化。"""


def scoped_rows(rows, reason):
    # 多件和成品的挂起原因可能同时命中，按商品类型分流，不把成品带入生产。
    other = "半成品" if reason == "成品" else "成品"
    return [d for d in rows if d.get("商品类型") != other]


def check_batch(batch, fresh):
    planned = {item.code: item for item in batch}
    if not planned or len(planned) != len(batch):
        raise ValueError("计划为空或条码重复")
    current = {}
    for item in fresh:
        if item.code in planned:
            if item.code in current:
                raise ValueError("复查条码重复")
            current[item.code] = item
    missing = planned.keys() - current.keys()
    changed = [code for code, item in current.items() if item != planned[code]]
    if not missing and not changed:
        return
    labels = dict(order="订单号", reason="挂起原因", material="材质", color="颜色",
                  qty="张数", pushed="推送时间", deadline="发货截止时间", ok="核验状态",
                  kind="单多", model="型号", exclusion="排除原因",
                  order_total="总件数", partial="整单齐套状态", product_code="商品编码",
                  split_name="独立批规则")
    details = []
    if missing:
        details.append(f"缺少 {len(missing)} 个计划条码：" + "、".join(sorted(missing)[:5]))
    if changed:
        details.append(f"{len(changed)} 个条码明细不同")
        for code in changed[:3]:
            old, new = planned[code], current[code]
            diff = []
            for field in fields(old):
                key = field.name
                a, b = getattr(old, key), getattr(new, key)
                if a != b:
                    diff.append(f"{labels.get(key, key)} {a} → {b}")
            details.append(f"条码 {code}：" + "，".join(diff))
    orders = {planned[code].order for code in missing.union(changed)}
    orders.update(current[code].order for code in changed)
    raise OrderChanged("订单已变化 · " + "；".join(details), orders)


class ConnectedERP:
    def __init__(self, check, display, dispatch, closing):
        self.check = check
        self.display = display
        self.dispatch = dispatch
        self.closing = closing
        self.stage = "内置方果"
        self.report = lambda _: None
        self.layout_verified = lambda before, after: None
        self.state = "网页待确认"
        self.scope = None
        self.observed_scope = None
        self.period = None
        self.factory_changed = lambda _: None
        self.remember = lambda *_: None
        self.prepared = None
        self.submit_until = None
        self.preview_finished = None

    def close(self):
        self.prepared = None

    def call(self, op, **kwargs):
        reply = queue.Queue()
        timeout = 7 if op == "status" else 90
        end = time.time() + timeout
        self.dispatch(
            (dict(op=op, scope=self.scope, expires=int(end * 1000), **kwargs), reply)
        )
        while not self.closing.is_set():
            try:
                answer = reply.get(timeout=0.1)
                break
            except queue.Empty:
                if time.time() > end + 1:
                    raise ConnectionLost(f"内置页面未响应（{op}，等待 {timeout} 秒），请重新进入订单审核")
        else:
            raise ConnectionLost("窗口已关闭")
        if op == "submit" and answer.get("notClicked") is True:
            return answer
        if "error" in answer:
            error = answer["error"]
            if error in ("已停止", "已停止；已撤销本轮勾选"):
                raise InterruptedError(error)
            if op == "status" or any(
                x in error
                for x in ("日期已变化", "登录", "原页面", "审核页", "工厂编号")
            ):
                self.state = "待登录" if error == "登录已失效" else "网页待确认"
                self.display(error)
                raise ConnectionLost(error)
            raise ValueError(error)
        return answer

    def inspect(self, *, session_only=False):
        for attempt in range(3):
            try:
                reply = self.call("status")
                break
            except ConnectionLost as exc:
                self.observed_scope = None
                if attempt == 2 or str(exc) not in ("审核页面加载中", "审核页菜单未就绪"):
                    raise
                if self.closing.wait(0.5):
                    raise ConnectionLost("窗口已关闭") from exc
        if reply.get("reviewReady") is False:
            self.observed_scope = None
            self.factory_changed(reply["factory"])
            self.state = "已连接 · 已登录"
            self.display(f"工厂 {reply['factory']}    ·    建批前请返回订单审核页")
            if session_only:
                return
            raise ConnectionLost("请返回方果订单审核页")
        scope = {k: reply[k] for k in ("factory", "dates")}
        if hasattr(self, "factory_changed"):
            self.factory_changed(scope["factory"])
        start, end = [datetime.strptime(d, "%Y-%m-%d %H:%M:%S") for d in scope["dates"]]
        if start > end:
            raise ConnectionLost("日期范围有误")
        self.observed_scope = (scope["factory"], tuple(scope["dates"]))
        self.display(f"工厂 {scope['factory']}    ·    推单日期   {start}  至  {end}")
        self.state = "已连接 · 已登录"
        return scope, (start, end)

    def status(self):
        try:
            self.inspect(session_only=True)
        except ConnectionLost as exc:
            if str(exc) != "登录已失效":
                self.state = "网页待确认"
            return self.state
        return self.state

    def login(self):
        self.scope, self.period = self.inspect()
        self.partner_cache = {}
        self.preview_finished = None
        self.verified_parts = {}

    def ensure_scope(self):
        if self.inspect()[0] != self.scope:
            raise ConnectionLost("工厂或推单日期已变化，请重新开始")

    def diagnosis(self, ex):
        return f"{self.stage} · {str(ex)[:200]}"

    def partners(self, r, data, batched=None, preview=False):
        """生产补查同单成品。货架成品独立核对，不依赖生产列表。"""
        if r.reason == "成品" or not incomplete_orders(data, batched=batched):
            return {}
        # 同一订单中，10:30 前已核实的非裁剪条码也计入整单件数。
        prior = {}
        kinds = ("单件", "多件") if r.reason == MIXED_KIND else (r.reason,)
        for kind in kinds:
            for order, part in getattr(self, "verified_parts", {}).get(kind, {}).items():
                prior.setdefault(order, {}).update(part)
        visible = {d["条码"].strip() for d in data}
        merged = {order: {code: n for code, n in prior[order].items() if code not in visible}
                  for order in incomplete_orders(data) if order in prior}
        if not incomplete_orders(data, merged, batched=batched):
            return merged
        for order, part in self.partner_rows("成品", preview).items():
            merged.setdefault(order, {}).update(part)
        return merged

    def partner_rows(self, reason, preview=False):
        if reason in self.partner_cache:
            return self.partner_cache[reason]
        self.report(f"按订单号和完整条码核对另一类明细 · {reason}")
        other = Rule(reason=reason, materials="", colors="", node=True)
        self.check()
        reply = self.call("query", rule=asdict(other))
        self.check()
        if preview and reason == "成品":
            self.preview_finished = (time.monotonic(), reply)
        lookup = {k: v.copy() for k, v in getattr(self, "verified_parts", {}).get(reason, {}).items()}
        for d in reply["rows"]:
            if (d.get("挂起状态") != reason or d.get("审核状态") != "未审核"
                or d.get("商品类型") != ("成品" if reason == "成品" else "半成品")
                or not d.get("总件数")):
                continue
            lookup.setdefault(d["订单号"], {})[d["条码"].strip()] = int(d["总件数"])
        self.partner_cache[reason] = lookup
        return lookup

    def query(self, r, api_rows=None, *, preview=False):
        try:
            return self._query(r, api_rows, preview)
        except ValueError as ex:
            if "缺少序号" not in str(ex) and not str(ex).startswith(("订单列表发生变化", "查询结果已变化")):
                raise
            self.check()
            self.report(f"{ex}，清除补查缓存，重新搜索{r.reason}{r.finished_kind}并核对整单")
            self.partner_cache.clear()
            self.preview_finished = None
            self.counts = None
            try:
                return self._query(r, api_rows)
            except ValueError as retry:
                if "缺少序号" in str(retry):
                    raise IncompleteList(str(retry)) from retry
                raise

    def _query(self, r, api_rows=None, preview=False):
        if not hasattr(self, "partner_cache"):
            self.partner_cache = {}
        self.stage = "内置方果 · 查询" + r.reason
        self.check()
        # factory.js checks the bound factory and dates before and after every search.
        cached = self.preview_finished
        if not preview or r.reason == "成品":
            self.preview_finished = None
        if (preview and cached and r.grouped_finished and not (r.materials or r.colors or r.finished_kind)
                and time.monotonic() - cached[0] <= 30):
            self.ensure_scope()
            self.report("复用本轮补查的成品列表，按材质分组")
            reply = cached[1]
        else:
            self.report("沿用当前页面和推单日期，更新筛选条件")
            reply = self.call("query", rule=asdict(r))
        self.check()
        if reply.get("catalog"):
            self.remember(r.reason, r.materials, reply["catalog"])
        data = scoped_rows(reply["rows"], r.reason)
        self.empty_reason = reply.get("note", "")
        self.counts = (len({d["订单号"] for d in data}), len({d["条码"] for d in data}))
        self.report(
            f"命中 {self.counts[0]} 单 / {self.counts[1]} 码 " + self.empty_reason
        )
        before = len(self.partner_cache)
        # 成品可以直接从货架取得：先建批的成品张数从生产应产量里扣掉。
        batched = {order: len(part) for order, part in
                   getattr(self, "verified_parts", {}).get("成品", {}).items()}
        partners = self.partners(r, data, batched, preview)
        def candidates():
            return any(spec["shops"] and matches_split(spec, d.get("材质"), product_code_from_row(d))
                       for spec in r.active_splits for d in data)

        if len(self.partner_cache) != before and (not preview or candidates()):
            self.check()
            reply = self.call("query", rule=asdict(r))
            self.check()
            data = scoped_rows(reply["rows"], r.reason)
            self.empty_reason = reply.get("note", "")
            self.counts = (len({d["订单号"] for d in data}), len({d["条码"] for d in data}))
        if isinstance(api_rows, factory_lookup.FactoryRows):
            items = parse(data, r.reason, None, partners, batched)
            held = factory_lookup.check_orders(self, items, api_rows)
            checked = api.enrich((x for x in items if x.order not in held), api_rows, partners, batched)
            by_code = {x.code: x for x in checked}
            items = [replace(x, ok=False, partial=False, exclusion=held[x.order])
                     if x.order in held else by_code[x.code] for x in items]
        else:
            items = parse(data, r.reason, api_rows, partners, batched)
        if r.reason == "成品" and api_rows is None and any(
            not x.ok and "本筛选命中" not in x.exclusion for x in items
        ):
            self.report("成品状态异常，重新查询一次核对")
            self.check()
            retry = self.call("query", rule=asdict(r))
            self.check()
            data = scoped_rows(retry["rows"], r.reason)
            self.empty_reason = retry.get("note", "")
            items = parse(data, r.reason, partners=partners, batched=batched)
            self.counts = (len({x.order for x in items}), len(items))
            self.report(f"复查命中 {self.counts[0]} 单 / {self.counts[1]} 码")
        if r.active_splits:
            # 只复用本次查询内相同店铺范围的结果。复查必须重新筛选。
            shop_codes = {}
            for spec in r.active_splits:
                targets = [i for i, x in enumerate(items) if not x.split_name
                           and matches_split(spec, x.material, x.product_code)]
                if not targets:
                    continue
                shops = spec["shops"]
                if shops and shops not in shop_codes:
                    self.check()
                    self.report(f"核对独立批 · {spec['name']} · 店铺 {shops}")
                    answer = self.call("matchShops", shops=shops.split(","), baseline=reply["rows"])
                    self.check()
                    shop_codes[shops] = set(answer["codes"])
                hits = 0
                for i in targets:
                    if not shops or items[i].code in shop_codes[shops]:
                        items[i] = replace(items[i], split_name=spec["name"])
                        hits += 1
                self.report(f"独立批 · {spec['name']} · 命中 {hits} 张")
            required = {spec["material"] for spec in r.active_splits if spec["words"]}
            items = [replace(x, ok=False, partial=False, exclusion="商品编码缺失，无法判断独立批")
                     if x.material in required and not x.product_code and not x.exclusion.startswith(factory_lookup.MISSING)
                     else x for x in items]
        missing_codes = sum(not x.product_code for x in items)
        if missing_codes:
            self.report(f"{missing_codes} 张未读到商品编码，且材质、颜色、型号、图号未齐，明细显示 —")
        self.gaps = gaps(data, partners, finished=r.reason == "成品", batched=batched)
        self.partial = len(self.gaps)
        matched = set() if r.reason == "成品" else (
            set(partners) & (incomplete_orders(data) - set(self.gaps)))
        for order in matched:
            self.report(f"订单 {order} · 整单核对通过 · 补查条码 " + "、".join(partners[order]))
        for order, need in self.gaps.items():
            self.report(f"订单 {order} · 整单未齐（暂缓）· 还差 {need} 张")
        if any(
            not r.matches(x) or not self.period[0] <= x.pushed <= self.period[1]
            for x in items
        ):
            raise ValueError("订单未通过规则或日期复核")
        return items

    def prepare(self, r, b, api_rows):
        self.prepared = None
        try:
            # 同一单的普通款和特殊款分流后，复查仍用原材质范围核齐整单。
            review = replace(r, materials=r.review_materials) if r.review_materials else r
            fresh = self.query(review, api_rows)
        except ValueError as ex:
            if str(ex).startswith(("搜索未响应","搜索结果未加载","材质筛选未清空","材质选项与订单明细不一致")):
                raise FilterError(f"筛选复查失败 · {ex}") from ex
            raise
        if not fresh and getattr(self, "empty_reason", "").startswith(("材质无匹配项","颜色无匹配项","搜索结果为零")):
            raise FilterError(f"筛选复查失败 · 目标 {r.label} · {self.empty_reason}")
        check_batch(b, fresh)
        codes = [x.code for x in b]
        self.check()
        self.stage = "核对勾选与排版"
        args = dict(codes=codes, layout=r.layout)
        self.report(f"排版方案 · 目标 {r.layout} · {r.label}")
        result = self.call("prepare", **args)
        if not result.get("ready"):
            raise ValueError("未完成勾选")
        if result.get("after") != r.layout:
            raise ValueError(f"排版方案未核实，目标 {r.layout}，当前 {result.get('after') or '未知'}")
        before = result.get("before") or "未识别"
        self.report(f"排版方案 · 已核实 {r.layout}（无需切换）" if before == r.layout else
                    f"排版方案 · {before} → {r.layout}（勾选后已核实）")
        self.layout_verified(before, result["after"])
        self.prepared = args

    def release(self, b):
        """仅限尚未发送提交指令的本轮勾选，停止时也要允许清理。"""
        self.stage = "撤销本批勾选"
        if not self.call("release", codes=[x.code for x in b]).get("released"):
            raise ValueError("未取消勾选")
        self.prepared = None

    def submit(self, b):
        try:
            self.check()
            if self.submit_until and datetime.now() >= self.submit_until:
                raise InterruptedError("已到提交截止时间")
        except InterruptedError as ex:
            raise NotSubmitted(str(ex)) from ex
        self.stage = "提交并核验批次"
        args = self.prepared
        self.prepared = None
        if not args or args["codes"] != [x.code for x in b]:
            raise NotSubmitted("计划不一致")
        if self.submit_until:
            args["submitUntil"] = int(self.submit_until.timestamp() * 1000)
        response = self.call("submit", allowSubmit=True, **args)
        if response.get("notClicked") is True:
            raise NotSubmitted(response.get("reason") or response.get("error") or "审核未点击")
        if response.get("commitUnknown") is True:
            self.report("未收到明确点击结果，仅反查整批条码，不重复提交")
        elif not response.get("clicked"):
            raise ValueError("提交状态未知")
        else:
            self.report(f"已点击审核，正在逐码核验本批 {len(b)} 码")
        error = None
        for attempt in range(5):
            time.sleep(2)
            try:
                self.ensure_scope()
                number = factory_lookup.verify(self, b)
                self.ensure_scope()
                return number
            except InterruptedError:
                raise
            except Exception as ex:
                error = ex
                self.report(f"批次号核验 {attempt + 1}/5 未通过 · {str(ex)[:80]}")
        raise PendingVerification(f"整批核验失败，保留待核实锁定：{error}") from error
