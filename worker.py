import threading, queue, traceback
from PySide6.QtCore import QThread, Signal
from engine import *
from connected import ConnectedERP, ConnectionLost, IncompleteList
import api


class MorningEnded(Exception):
    """早班正常截止，保留当日后续调度。"""


def finished_display(rule, found, planned=None, blocked=(), now=None, merged=(), manual=False):
    groups = {group: [] for group in FINISHED_GROUPS}
    orders = defaultdict(set)
    for item in found:
        group = finished_group(item.material)
        groups.setdefault(group, []).append(item)
        orders[item.order].add(group)
    batches = defaultdict(list)
    for batch in planned or ():
        batches[finished_group(batch[0].material)].append(batch)

    entries = []
    for group, items in groups.items():
        label = rule.for_items(items).label if items else "成品 · " + "、".join(group)
        counts = (len({x.order for x in items}), count(items))
        if not items or planned is None:
            entries.append((label, counts, "核对中" if items else "无匹配订单", ""))
            continue
        selected = {x.code for batch in batches[group] for x in batch}
        reasons = []
        for x in items:
            if x.code in selected:
                continue
            if x.code in blocked:
                reason = "已处理或已锁定"
            elif len(orders[x.order]) > 1:
                reason = "订单跨成品组，暂缓"
            elif not x.ok and not (x.partial and x.order in merged):
                reason = x.exclusion or "状态未通过"
            elif held_model(x, now):
                reason = "裁剪有图，10:30 起可参与"
            else:
                reason = "本轮未选择或同单暂缓" if manual else "同单暂缓或等待成批"
            reasons.append(f"条码 {x.code} · {reason}")
        detail = f"本组命中 {counts[0]} 单、{counts[1]} 张，计划 {len(selected)} 张。" + "；".join(reasons)
        if not selected:
            entries.append((label, counts, "本轮未建批", detail))
        for number, batch in enumerate(batches[group], 1):
            name = rule.for_items(batch).label
            if len(batches[group]) > 1:
                name += f" · 第 {number} 批"
            entries.append((name, (len({x.order for x in batch}), count(batch)),
                            "通过" if not reasons else f"本组另有 {len(reasons)} 张未入批", detail))
    return entries


class Worker(QThread):
    options_ready = Signal(str, object)
    web_request = Signal(object)
    message = Signal(str)
    actual_rule = Signal(int, str)
    finished_rows = Signal(int, object)
    result = Signal(int, object, str, str)
    summary = Signal(str)
    display = Signal(str)
    session = Signal(str)
    api_state = Signal(str)
    done = Signal(bool)
    ask = Signal(str)
    quantities = Signal(object)
    sync_ready = Signal(object, str)

    def __init__(self, root):
        super().__init__()
        self.factory_id = ""
        self.simulated = set()
        self.automatic_morning = False
        self.batch_rows = {}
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
            if args[0] == "sync":
                _, jobs, api_key = args
                try:
                    self.sync_batches(jobs, api_key)
                except Exception as ex:
                    self.sync_ready.emit([], str(ex)[:200])
                continue
            try:
                self.erp.stage = "启动任务"
                try:
                    self.execute(*args)
                except MorningEnded:
                    self.message.emit("已到早班截止时间，剩余订单等待后续节点")
                    self.summary.emit("早班截止，未提交剩余批次")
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

    def sync_batches(self, jobs, key):
        """按记录日期只读查询已审单，用同批条码反查 batchNo 并回填，不写订单状态。"""
        days = {}
        for job, ts, codes in jobs:
            days.setdefault(ts[:10], []).append((job, codes))
        ready, notes = [], []
        for day, group in days.items():
            try:
                rows = api.fetch(
                    key, datetime.strptime(day, "%Y-%m-%d"), self.check, audited=True
                )
            except InterruptedError:
                raise
            except Exception as ex:
                notes.append(f"{day} 查询失败 · {str(ex)[:100]}")
                continue
            self.message.emit(f"同步批次号 · {day} 已审单 {len(rows)} 个条码")
            for job, codes in group:
                numbers = {
                    str(rows[code][2].get("batchNo") or "")
                    for order, code in codes
                    if code in rows and str(rows[code][0].get("tid")) == order
                }
                numbers.discard("")
                if len(numbers) == 1:
                    ready.append((job, numbers.pop()))
                else:
                    notes.append(
                        f"记录 {job} · "
                        + ("未查到批次号" if not numbers else "匹配到多个批次号，请人工补录")
                    )
        self.sync_ready.emit(ready, "；".join(notes))

    def execute(self, action, rules, mode, key, urgent, factory=None, choose=False,
                morning_minimum=0):
        log = self.message.emit
        now = datetime.now()
        self.waiting_morning = False
        self.automatic_morning = bool(morning_minimum)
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
        if action == "morning" and not morning_minimum:
            self.simulated = set()
        blocked = self.store.blocked()
        if action in ("node", "run") and not mode:
            blocked.update(self.simulated)
        live = action != "demo"
        if live and mode and self.store.pending():
            raise ValueError("有待核实批次，请先到记录页处理")
        if live and mode and not key:
            raise ValueError("当前版本正式提交需工厂 API Key 核对整单及异常状态")
        period = None
        failed = 0
        self.unread_batches = 0
        model_details = {}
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
            if morning_minimum:
                if action != "morning" or shift_action(now) != "morning":
                    return
                log("检测早班可建批订单")
                candidates = []
                for rule in rules:
                    self.check()
                    if shift_action(datetime.now()) != "morning":
                        return
                    try:
                        candidates.extend(self.erp.query(rule, rows if rows or mode else None))
                    except IncompleteList as ex:
                        log(f"早班检测跳过 {rule.label} · {ex}")
                ready, _, _ = plan(candidates, rules, now, urgent, blocked, period)
                total = len({x.order for _, batch in ready for x in batch})
                if shift_action(datetime.now()) != "morning":
                    return
                if total < morning_minimum:
                    self.waiting_morning = True
                    message = f"早班可建批 {total}/{morning_minimum} 单，截止前每分钟复查"
                    log(message)
                    self.summary.emit(message)
                    return
                self.simulated.clear()
                log(f"早班达到 {total} 单，重新核对并分批")
            for i, r in enumerate(rules):
                if self.automatic_morning and shift_action(datetime.now()) != "morning":
                    raise MorningEnded
                if action == "morning" and mode and r.finished_kind == "单件":
                    production, _, excluded_orders = plan(
                        items, rules, now, urgent, blocked, period
                    )
                    self.show_batch_plan(production, rules, results)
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
                    self.result.emit(i, None if r.grouped_finished else self.erp.counts, status, reason)
                    if (mode and not isinstance(ex, IncompleteList)) or isinstance(ex, (InterruptedError, ConnectionLost)):
                        raise
                    failed += 1
                    log("该规则跳过 · " + self.erp.diagnosis(ex))
                    if "已登录" not in self.refresh_session():
                        raise RuntimeError("请登录工厂端后重试")
                    continue
                actual = r if r.grouped_finished else r.for_items(found)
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
                    log(f"10:30 前仅暂缓裁剪有图 {held} 张，同单其他条码继续核对")
                status = (
                    "无匹配订单"
                    if not found
                    else (f"排除 {excluded} 条" if excluded else "通过")
                )
                gaps = self.erp.gaps if isinstance(self.erp, ConnectedERP) else {}
                partial = len(gaps)
                detail = f"已识别 {self.erp.counts[1]} 张，{partial} 单生产侧张数与应产量不符。"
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
                    status = f"裁剪有图暂缓 {held} 张"
                    detail += " 10:30 起可参与，裁剪有图条码：" + "、".join(
                        x.code for x in found if held_model(x, now))
                    model_details[i] = (self.erp.counts, status, detail)
                if partial:
                    status = f"整单未齐（暂缓） {partial} 单"
                    notices[i] = (self.erp.counts, gaps, detail)
                results[i] = found
                if r.grouped_finished:
                    self.finished_rows.emit(i, finished_display(r, found))
                    items.extend(found)
                    continue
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
                    f"跨规则已找齐 {len(merged)} 单，生产与货架成品分别成批，同排版的材质各自拆批 · "
                    + "、".join(sorted(merged))
                )
            for j, (counts, gaps, detail) in notices.items():
                if rules[j].grouped_finished:
                    continue
                held = [order for order in sorted(gaps) if order not in merged]
                found = [order for order in sorted(gaps) if order in merged]
                states = []
                if held:
                    states.append(f"整单未齐（暂缓） {len(held)} 单")
                if found:
                    states.append(f"跨规则已齐（按材质拆批） {len(found)} 单")
                if not states:
                    continue
                if held:
                    detail = "整单未齐（暂缓）：" + "、".join(
                        f"订单 {order}（还差 {gaps[order]} 张）" for order in held
                    ) + "。" + detail
                if found:
                    detail += "；跨规则已齐（按材质拆批）：" + "、".join(
                        f"订单 {order}（本类 {crossing[j][order][0]} 张 / 整单 "
                        f"{'、'.join(map(str, crossing[j][order][1]))} 张）"
                        for order in found
                    ) + "。"
                self.result.emit(j, counts, " · ".join(states), "；".join(extra[j] + [detail]))
        else:
            mode = 0
            items = demo(now)
            results, notices = {}, {}
            for i, r in enumerate(x for x in rules if x.enabled):
                matched = [x for x in items if r.matches(x)]
                if r.grouped_finished:
                    results[i] = matched
                    continue
                self.result.emit(
                    i,
                    (len({x.order for x in matched}), len({x.code for x in matched})),
                    "示例数据",
                    "仅用于演示",
                )
        self.check()
        if action in ("node", "run") and not mode:
            # 已模拟的同单条码仍用于件数核对，但不阻塞 10:30 后的剩余条码。
            items = [x for x in items if x.code not in self.simulated]
        if model_details:
            eligible, _, _ = plan(items, [replace(r, minimum=1) for r in rules],
                                  now, urgent, blocked, period, merged=merged)
            for i, (counts, status, detail) in model_details.items():
                if rules[i].grouped_finished:
                    continue
                ready = sum(count(b) for j, b in eligible if j == i)
                if i in notices:
                    missing = sum(order not in merged for order in notices[i][1])
                    if missing:
                        status += f" · 未齐 {missing} 单"
                    detail += "；" + "；".join(extra[i])
                self.result.emit(i, counts, f"可参与 {ready} 张 · {status}", detail)
        limits = None
        if choose and action == "run":
            rules = [replace(r, minimum=1) for r in rules]
            available, _, _ = plan(items, rules, now, urgent, blocked, period, merged=merged)
            counts = defaultdict(int)
            labels = defaultdict(list)
            for index, batch in available:
                key_id = batch_key(index, rules[index], batch[0])
                counts[key_id] += count(batch)
                labels[key_id].extend(batch)
            entries = []
            for key_id, total in counts.items():
                index = key_id[0] if isinstance(key_id, tuple) else key_id
                entries.append((key_id, rules[index].for_items(labels[key_id]).label, total))
            if counts:
                self.reply.clear()
                self.limits = None
                self.quantities.emit(entries)
                while not self.reply.wait(0.2):
                    self.check()
                if self.limits is None:
                    raise InterruptedError("取消数量选择")
                limits = self.limits
        batches, waiting, skipped = plan(
            items, rules, now, urgent, blocked, period, limits, merged
        )
        remaining = batches
        if action in ("run", "node", "demo"):
            self.show_batch_plan(batches, rules, results)
            for i, rule in enumerate(rules):
                if not rule.grouped_finished:
                    continue
                groups = defaultdict(set)
                for x in results.get(i, []):
                    groups[x.order].add(finished_group(x.material))
                for order, group_set in groups.items():
                    if len(group_set) > 1:
                        log(f"成品订单 {order} 跨材质组，暂缓以免拆单")
                if i in results:
                    self.finished_rows.emit(i, finished_display(
                        rule, results[i], [b for j, b in batches if j == i],
                        blocked, now, merged, limits is not None))
        if action == "morning":
            self.show_batch_plan(remaining, rules, results)
            batches = production + remaining
            skipped.extend(excluded_orders)
            sizes = ["、".join(str(count(b)) for j, b in batches if j == i) or ("无" if i in results else "查询异常")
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
            f"整单未齐（暂缓）{len(short)} 单   ·   跨规则已齐·未入批 {len(waiting_merge)} 单   ·   "
            f"其他排除 {len(other)} 单"
        )
        self.summary.emit(
            f"计划 {len(batches)} 批   ·   等待 {count(waiting)} 张   ·   "
            f"暂缓 {len(short)} 单   ·   未入批 {len(waiting_merge)} 单   ·   跳过 {failed} 条规则"
            + ("   ·   " + split if action == "morning" else "")
            + ("   ·   仅网页核对" if live and not rows else "")
        )
        if any(x.deadline is None for x in items):
            log("部分订单无承诺时间，按推送时间排序。")
        self.process_batches(remaining, rules, mode, key, now, period, live)
        if failed or self.unread_batches:
            message = f"本轮跳过 {failed} 条规则、{self.unread_batches} 个批次，详见日志"
            self.summary.emit(message)
            log(message)
        log("本轮已完成" if mode else "预览完成，未提交审核")

    def show_batch_plan(self, batches, rules, results):
        self.batch_rows = {}
        moved = {x.code for j, batch in batches if oil_rule(rules[j]) for x in batch}
        for i, rule in enumerate(rules):
            parts = [b for j, b in batches if j == i]
            independent = oil_rule(rule)
            found = results.get(i, [])
            transferred = 0
            if moved and not independent and rule.reason != "成品":
                remaining = [x for x in found if x.code not in moved]
                transferred = count(found) - count(remaining)
                if transferred and not parts:
                    counts = (len({x.order for x in remaining}), count(remaining))
                    self.finished_rows.emit(i, [(rule.for_items(remaining).label, counts,
                        f"已转独立批 {transferred} 张",
                        f"原查询 {count(found)} 张，剩余 {count(remaining)} 张未入批")])
            if not parts:
                continue
            if not rule.morning and (rule.grouped_finished or
                    (len(parts) < 2 and not independent and not transferred)):
                continue
            rows = []
            planned = sum(map(count, parts))
            if independent:
                self.message.emit(f"防辣椒油单独成批 {len(parts)} 批 · "
                                  + "、".join(str(count(b)) for b in parts))
                note = f"防辣椒油独立计划 {planned} 张"
            else:
                note = f"查询 {count(found)} 张，计划 {planned} 张"
                if transferred:
                    note += f"，转防辣椒油独立批 {transferred} 张"
            for n, batch in enumerate(parts, 1):
                name = rule.for_items(batch).label
                counts = (len({x.order for x in batch}), count(batch))
                rows.append((f"{name} · 第{n}/{len(parts)}批", counts, "已计划",
                             f"{note}，本批 {count(batch)} 张"))
                self.batch_rows[id(batch)] = (i, n-1, rows)
            self.finished_rows.emit(i, rows.copy())

    def batch_status(self, batch, status, detail=""):
        i, n, rows = self.batch_rows[id(batch)]
        name, counts, _, note = rows[n]
        rows[n] = (name, counts, status, note + detail)
        self.finished_rows.emit(i, rows.copy())

    def process_batches(self, batches, rules, mode, key, now, period, live):
        for index, b in batches:
            self.check()
            displayed = id(b) in self.batch_rows
            try:
                self.process_one(index, b, rules, mode, key, now, period, live)
            except IncompleteList as ex:
                # 仅重新查询阶段允许跳过，勾选、提交或核验异常仍中止。
                self.unread_batches += 1
                detail = f"{rules[index].label} · {ex}，本批跳过 {count(b)} 张"
                self.message.emit(detail)
                if displayed:
                    self.batch_status(b, "列表未读全", " · " + detail)
                elif not oil_rule(rules[index]):
                    self.result.emit(index, None, "列表未读全，部分或全部跳过", detail)
                continue
            except MorningEnded:
                self.batch_status(b, "早班截止", "")
                raise
            except Exception as ex:
                if displayed:
                    self.batch_status(b, "模拟异常" if not mode else "执行异常", " · " + str(ex))
                raise
            if displayed:
                self.batch_status(b, "已模拟" if not mode else "已核实")

    def process_one(self, index, b, rules, mode, key, now, period, live):
        log = self.message.emit
        if self.automatic_morning and shift_action(datetime.now()) != "morning":
            raise MorningEnded
        r = rules[index].for_items(b)
        label = r.label
        desc = f"{label}  ·  {r.layout}  /  {count(b)} 张，{len(set(x.order for x in b))} 单"
        log(desc)
        if mode == 0:
            if live:
                # 模拟也走完整勾选与排版，但绝不调用 submit（页面层另有 allowSubmit 硬闸）。
                self.erp.prepare(r, b, None)
                log("模拟已勾选条码并设置排版，未提交审核")
            self.store.record(r, b, "模拟" if live else "演示")
            if live:
                self.erp.release(b)
            if r.node or r.morning:
                self.simulated.update(x.code for x in b)
            return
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
        if self.automatic_morning and shift_action(datetime.now()) != "morning":
            self.erp.release(b)
            raise MorningEnded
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
