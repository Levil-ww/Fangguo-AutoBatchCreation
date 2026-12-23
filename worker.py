import threading, queue, traceback
from PySide6.QtCore import QThread, Signal
from engine import *
from connected import ConnectedERP, ConnectionLost
import api


class Worker(QThread):
    options_ready = Signal(str, object)
    web_request = Signal(object)
    message = Signal(str)
    actual_rule = Signal(int, str)
    result = Signal(int, object, str, str)
    summary = Signal(str)
    display = Signal(str)
    session = Signal(str)
    api_state = Signal(str)
    done = Signal(bool)
    ask = Signal(str)
    quantities = Signal(object)

    def __init__(self, root):
        super().__init__()
        self.factory_id = ""
        self.simulated = set()
        self.root = root
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.reply = threading.Event()
        self.closing = threading.Event()

    def check(self):
        while self.pause.is_set() and not self.stop.wait(0.15):
            pass
        if self.stop.is_set():
            raise InterruptedError("已停止")

    def refresh_session(self):
        try:
            state = self.erp.status()
        except Exception:
            state = "登录未确认"
        if state != getattr(self, "last_state", "未检测"):
            self.last_state = state
            self.session.emit(state)
            self.message.emit("网页 · " + state)
        return state

    def progress(self, step):
        self.message.emit("› " + step)

    def lookup(self, key, now, period=None):
        stats = {"orders": 0, "lines": 0}
        self.api_state.emit("查询中")
        self.message.emit(
            f"API · 推送日期 {str(period[0])+' 至 '+str(period[1]) if period else now.date()} · 本厂生产"
        )
        try:
            rows = api.fetch(key, now, self.check, stats=stats, period=period)
        except Exception:
            self.api_state.emit("查询失败")
            raise
        self.api_state.emit(f"{stats['orders']} 单 / {len(rows)} 码")
        self.message.emit(
            f"API · {stats['orders']} 单，{stats['lines']} 条明细，{len(rows)} 个条码，其中 {sum(bool(i[2].get('batchNo')) for i in rows.values())} 个有批次号。"
        )
        if not stats["orders"]:
            self.message.emit(
                "API 返回空列表，请对照网页命中数核对 Key 所属工厂、授权部门及待审订单覆盖范围。"
            )
        elif not rows:
            self.message.emit("接口有订单但未解析到条码，请检查条码字段。")
        return rows

    def remember(self, reason, materials, data):
        factory = self.erp.scope["factory"]
        self.factory_id = factory
        if not data.get("materials"):
            return
        key = "options:" + factory + ":" + reason
        saved = self.store.get(key, {})
        for field in ("materials", "colors"):
            saved[field] = list(
                dict.fromkeys(data.get(field, []) + saved.get(field, []))
            )
        if materials and data.get("colors"):
            saved.setdefault("by_material", {})[
                ",".join(sorted(materials.split(",")))
            ] = data["colors"]
        saved["updated"] = datetime.now().strftime("%m-%d %H:%M")
        self.store.put(key, saved)
        self.store.put("last_option_factory", factory)

    def run(self):
        self.store = Store(self.root / "jobs.db")
        self.erp = ConnectedERP(
            self.check, self.display.emit, self.web_request.emit, self.closing
        )
        self.erp.report = self.progress
        self.erp.remember = self.remember
        self.erp.factory_changed = lambda value: setattr(self, "factory_id", value)
        while True:
            try:
                args = self.queue.get(timeout=2)
            except queue.Empty:
                self.refresh_session()
                continue
            if args is None:
                break
            if args[0] == "options":
                _, token, reason, materials = args
                try:
                    self.erp.login()
                    data = self.erp.call(
                        "options", rule={"reason": reason, "materials": materials}
                    )
                    self.erp.ensure_scope()
                    self.remember(reason, materials, data)
                except Exception as ex:
                    data = {"error": str(ex)[:140]}
                self.options_ready.emit(token, data)
                continue
            try:
                self.erp.stage = "启动任务"
                self.execute(*args)
                self.refresh_session()
                self.done.emit(True)
            except Exception as ex:
                self.refresh_session()
                detail = self.erp.diagnosis(ex)
                if args[3]:
                    detail = detail.replace(args[3], "***")
                self.message.emit("任务中止 · " + detail[:240])
                if self.store.pending():
                    self.message.emit(
                        "提交结果不确定。已锁定本批，核实前禁止再次提交。"
                    )
                self.done.emit(False)
        self.store.db.close()
        self.erp.close()

    def execute(self, action, rules, mode, key, urgent, factory=None, choose=False):
        log = self.message.emit
        now = datetime.now()
        if action == "login":
            self.erp.login()
            if "已登录" not in self.refresh_session():
                log("请在软件内完成登录。软件会自动检测当前页面。")
            return
        if action == "test":
            if not key:
                raise ValueError("请填写工厂 API Key")
            self.lookup(
                key,
                now,
                self.erp.inspect()[1] if "已登录" in self.refresh_session() else None,
            )
            return
        if action == "node":
            mode = 0
        if action == "morning":
            self.simulated = set()
        blocked = self.store.blocked()
        if action in ("node", "run") and not mode:
            blocked.update(getattr(self, "simulated", set()))
        live = action != "demo"
        if live and mode and self.store.pending():
            raise ValueError("有待核实批次，请先到记录页处理")
        if live and mode and not key:
            raise ValueError("当前版本正式提交需工厂 API Key 核对整单及异常状态")
        period = None
        failed = 0
        production = []
        excluded_orders = []
        merged = set()
        if live:
            items = []
            if isinstance(self.erp, ConnectedERP):
                self.erp.login()
                self.refresh_session()
                if factory and self.erp.scope["factory"] != factory:
                    raise ValueError("启动建批绑定的工厂不一致")
                self.erp.verified_parts = self.store.verified_parts(self.erp.scope["factory"])
                period = self.erp.period
                log(
                    f"绑定工厂 {self.erp.scope['factory']} · {period[0]} 至 {period[1]}"
                )
            rows = self.lookup(key, now, period) if key else None
            if rows == {} and not mode:
                log("接口无可用条码，本轮仅做网页模拟，张数未经接口核对。")
            results, notices = {}, {}
            rules = [x for x in rules if x.enabled]
            for i, r in enumerate(rules):
                if action == "morning" and r.finished_kind == "单件":
                    production, _, excluded_orders = plan(
                        items, rules, now, urgent, blocked, period
                    )
                    self.process_batches(production, rules, mode, key, now, period, live)
                    self.check()
                    items = []
                    log("标准单件处理结束，查询货架成品")
                    if key:
                        rows = self.lookup(key, now, period)
                self.erp.counts = None
                self.result.emit(i, None, "查询中", "")
                log("查询 · " + r.label)
                try:
                    found = self.erp.query(r, rows if rows or mode else None)
                except Exception as ex:
                    reason = self.erp.diagnosis(ex)
                    status = "列表未读全" if "缺少序号" in str(ex) else "查询异常"
                    if isinstance(ex, InterruptedError):
                        status = "已停止"
                    elif "Timeout" in str(ex):
                        status = next(
                            (
                                v + "超时"
                                for k, v in [
                                    ("材质", "材质选择"),
                                    ("颜色", "颜色选择"),
                                    ("日期", "日期选择"),
                                    ("搜索", "搜索"),
                                ]
                                if k in self.erp.stage
                            ),
                            "查询超时",
                        )
                    elif "张数" in str(ex) or "生产数量" in str(ex):
                        status = "张数待核实"
                    elif "接口" in str(ex):
                        status = "接口待核实"
                    self.result.emit(i, self.erp.counts, status, reason)
                    if mode or isinstance(ex, (InterruptedError, ConnectionLost)):
                        raise
                    failed += 1
                    log("该规则跳过 · " + self.erp.diagnosis(ex))
                    if "已登录" not in self.refresh_session():
                        raise RuntimeError("请登录工厂端后重试")
                    continue
                actual = r.for_items(found)
                if actual != r:
                    rules[i] = r = actual
                    self.actual_rule.emit(i, r.label)
                    log("本轮实际命中 · " + r.label)
                log(
                    f"网页核对通过 {sum(x.ok for x in found)} 条，排除 {sum(not x.ok for x in found)} 条"
                )
                held = sum(held_model(x, now) for x in found)
                excluded = sum(not x.ok for x in found)
                if held:
                    log(f"10:30 前暂缓 {held} 张裁剪有图或型号缺失的明细，关联整单暂缓")
                status = (
                    "无匹配订单"
                    if not found
                    else (f"排除 {excluded} 条" if excluded else "通过")
                )
                gaps = self.erp.gaps if isinstance(self.erp, ConnectedERP) else {}
                partial = len(gaps)
                detail = f"已识别 {self.erp.counts[1]} 张，{partial} 单条码数与网页总件数不符。"
                if excluded:
                    details = []
                    for x in found:
                        if x.ok:
                            continue
                        note = f"订单 {x.order} · 条码 {x.code} · {x.exclusion or '接口状态或整单件数未通过'}"
                        log(note)
                        details.append(note)
                    detail = f"通过 {len(found)-excluded} 张，排除 {excluded} 张。" + "；".join(details)
                if held:
                    status = f"型号暂缓 {held} 张"
                    detail += " 10:30 前排除裁剪有图或缺少型号的订单。"
                if partial:
                    status = f"整单未齐（暂缓） {partial} 单"
                    notices[i] = (self.erp.counts, gaps, detail)
                results[i] = found
                self.result.emit(
                    i,
                    self.erp.counts,
                    status,
                    (
                        detail
                        if partial or held or excluded
                        else (
                            (self.erp.empty_reason or "筛选后无匹配订单")
                            if not found
                            else ("已按网页字段核对" if not rows else "已与接口核对")
                        )
                    ),
                )
                items.extend(found)
            extra = defaultdict(list)
            crossing = defaultdict(dict)
            enabled = [r for r in rules if r.enabled]
            for order, parts, state, seen, totals in cross_rule_orders(results):
                labels = "；".join(f"{enabled[j].label}：{', '.join(part)}" for j, part in parts.items())
                layouts = {enabled[j].layout for j in parts}
                outcome = "按生产和成品分别核对" if len(layouts) == 2 else "按同类整单核对"
                info = f"订单 {order} · {state} {seen}/{'、'.join(map(str, totals))} · {labels} · {outcome}"
                log(info)
                for j, part in parts.items():
                    extra[j].append(info)
                    if state == "跨规则已找齐":
                        crossing[j][order] = (len(part), totals)
            merged = cross_rule_ready(items, results)
            if merged:
                log(
                    f"跨规则已找齐（待合并） {len(merged)} 单，按整单参与分批，生产与货架成品分别成批 · "
                    + "、".join(sorted(merged))
                )
            for j, (counts, gaps, detail) in notices.items():
                held = [order for order in sorted(gaps) if order not in merged]
                found = [order for order in sorted(gaps) if order in merged]
                states = []
                if held:
                    states.append(f"整单未齐（暂缓） {len(held)} 单")
                if found:
                    states.append(f"跨规则已齐（待合并） {len(found)} 单")
                if not states:
                    continue
                if held:
                    detail = "整单未齐（暂缓）：" + "、".join(
                        f"订单 {order}（还差 {gaps[order]} 张）" for order in held
                    ) + "。" + detail
                if found:
                    detail += "；跨规则已齐（待合并）：" + "、".join(
                        f"订单 {order}（本类 {crossing[j][order][0]} 张 / 整单 "
                        f"{'、'.join(map(str, crossing[j][order][1]))} 张，还差 0 张）"
                        for order in found
                    ) + "。"
                self.result.emit(j, counts, " · ".join(states), "；".join(extra[j] + [detail]))
        else:
            mode = 0
            items = demo(now)
            results, notices = {}, {}
            for i, r in enumerate(x for x in rules if x.enabled):
                matched = [x for x in items if r.matches(x)]
                self.result.emit(
                    i,
                    (len({x.order for x in matched}), len({x.code for x in matched})),
                    "示例数据",
                    "仅用于演示",
                )
        self.check()
        limits = None
        if choose and action == "run":
            rules = [replace(r, minimum=1) for r in rules]
            available, _, _ = plan(items, rules, now, urgent, blocked, period, merged=merged)
            counts = defaultdict(int)
            for index, batch in available:
                counts[index] += count(batch)
            if counts:
                self.reply.clear()
                self.limits = None
                self.quantities.emit([(i, rules[i].label, counts[i]) for i in sorted(counts)])
                while not self.reply.wait(0.2):
                    self.check()
                if self.limits is None:
                    raise InterruptedError("取消数量选择")
                limits = self.limits
        batches, waiting, skipped = plan(
            items, rules, now, urgent, blocked, period, limits, merged
        )
        remaining = batches
        if action == "morning":
            batches = production + remaining
            skipped.extend(excluded_orders)
            sizes = ["、".join(str(count(b)) for j, b in batches if j == i) or "无"
                     for i in range(len(rules))]
            split = "   ".join(f"{name} {size}" for name, size in zip(
                ("吸水皮革", rules[1].materials, "成品单件", "成品多件"), sizes))
            log("各批张数 · " + split)
        by_order = defaultdict(list)
        for x in items:
            by_order[x.order].append(x)
        short = {order for order in skipped if any(x.partial and not x.ok for x in by_order[order])}
        waiting_merge = {order for order in skipped if order in merged} - short
        other = set(skipped) - short - waiting_merge
        log(
            f"计划 {len(batches)} 批   ·   等待 {count(waiting)} 张   ·   "
            f"整单未齐（暂缓）{len(short)} 单   ·   跨规则已齐（待合并）{len(waiting_merge)} 单   ·   "
            f"其他排除 {len(other)} 单"
        )
        self.summary.emit(
            f"计划 {len(batches)} 批   ·   等待 {count(waiting)} 张   ·   "
            f"暂缓 {len(short)} 单   ·   待合并 {len(waiting_merge)} 单   ·   跳过 {failed} 条规则"
            + ("   ·   " + split if action == "morning" else "")
            + ("   ·   仅网页核对" if live and not rows else "")
        )
        if any(x.deadline is None for x in items):
            log("部分订单无承诺时间，按推送时间排序。")
        self.process_batches(remaining, rules, mode, key, now, period, live)
        if failed:
            log(f"本轮跳过 {failed} 条规则，本次预览仅含已核对的订单。")
        log("本轮已完成" if mode else "预览完成，未提交审核")

    def process_batches(self, batches, rules, mode, key, now, period, live):
        log = self.message.emit
        for index, b in batches:
            self.check()
            r = rules[index].for_items(b)
            label = r.label
            desc = f"{label}  ·  {r.layout}  /  {count(b)} 张，{len(set(x.order for x in b))} 单"
            log(desc)
            if mode == 0:
                self.store.record(r, b, "模拟" if live else "演示")
                if r.node or r.morning:
                    self.simulated.update(x.code for x in b)
                continue
            if mode == 1:
                self.reply.clear()
                self.ask.emit(
                    desc
                    + "\n\n"
                    + "\n".join(f"{x.order}  /  {x.code}  /  {x.qty} 张" for x in b)
                )
                while not self.reply.wait(0.2):
                    self.check()
                if not self.accept:
                    raise InterruptedError("取消本轮提交")
            self.check()
            rows = api.fetch(key, now, self.check, period=period)
            self.erp.prepare(r, b, rows)
            if (
                now.date() != datetime.now().date()
                or (r.morning and shift_action(now) == "morning" and shift_action(datetime.now()) != "morning")
                or self.pause.is_set()
                or self.stop.is_set()
            ):
                raise InterruptedError("计划失效，请重新运行")
            job = self.store.record(r, b, factory=self.factory_id)
            no = self.erp.submit(b, key)
            self.store.finish(job, no)
            log("已核实批次 " + no)
