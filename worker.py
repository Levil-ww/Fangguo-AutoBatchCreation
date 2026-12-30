import threading, queue, traceback, time
from PySide6.QtCore import QThread, Signal
from engine import *
from connected import ConnectedERP, NotSubmitted, ConnectionLost, IncompleteList, OrderChanged, FilterError
import api
import factory_lookup
import gallery
from types import SimpleNamespace
from connected import PendingVerification


class MorningEnded(Exception):
    """早班正常截止，保留当日后续调度。"""


def reconcile_barcodes(results, rules, requery, log, previous=None, excluded=()):
    """只复查核验结论不同的整单，保留每条规则原来的查询范围。"""
    labels = dict(order="订单号", reason="挂起原因", material="材质", color="颜色",
                  qty="张数", pushed="推送时间", deadline="发货截止时间", kind="单多",
                  model="型号", order_total="总件数", ok="核验状态", partial="整单齐套状态",
                  exclusion="排除原因")
    def facts(x):
        return replace(x, ok=True, partial=False, exclusion="")

    seen, held, retry = {}, set(excluded), set()
    for i, items in (previous or {}).items():
        for x in items:
            seen.setdefault(x.code, (i, x))
    for i, items in results.items():
        for x in items:
            j, old = seen.setdefault(x.code, (i, x))
            if old == x:
                continue
            changes = "；".join(f"{name}「{getattr(old,k)}」→「{getattr(x,k)}」"
                                for k,name in labels.items() if getattr(old,k) != getattr(x,k))
            log(f"条码冲突 {x.code} · 订单 {old.order} · 规则 {j+1} {rules[j].label} / "
                f"规则 {i+1} {rules[i].label} · {changes}")
            if j in results and facts(old) == facts(x):
                retry.add(x.order)
            else:
                held.update((old.order, x.order))
    retry -= held
    if retry:
        log("条码核验结果不一致，重新查询整单 · " + "、".join(sorted(retry)))
        indices = [i for i, items in results.items() if any(x.order in retry for x in items)]
        fresh = requery(indices)
        verified = {}
        for i in indices:
            before = {x.code:x for x in results[i] if x.order in retry}
            after = {}
            for x in fresh[i]:
                if x.code in seen and seen[x.code][1].order != x.order:
                    held.update((seen[x.code][1].order, x.order))
                    log(f"复查条码 {x.code} 订单号变化 · {seen[x.code][1].order} → {x.order}")
                if x.order not in retry:
                    continue
                after[x.code] = x
                if (not x.ok or x.code not in before or facts(x) != facts(before[x.code])
                        or verified.setdefault(x.code, x) != x):
                    held.add(x.order)
                    log(f"复查未通过 · 规则 {i+1} · 订单 {x.order} · 条码 {x.code} · {x.exclusion or '明细不一致'}")
            for code in before.keys() - after.keys():
                held.add(before[code].order)
                log(f"复查缺少条码 {code} · 规则 {i+1} · 订单 {before[code].order}")
        passed = retry - held
        if passed:
            log("条码整单复查通过 · " + "、".join(sorted(passed)))
        for i in indices:
            results[i] = [verified[x.code] if x.order in passed else x for x in results[i]]
    if held:
        log("条码冲突，整单暂缓 · " + "、".join(sorted(held)))
        for i, items in results.items():
            results[i] = [replace(x, ok=False, partial=False, exclusion="条码冲突，整单暂缓")
                          if x.order in held else x for x in items]
    return held


def finished_display(rule, found, planned=None, blocked=(), now=None, merged=(), manual=False, row_map=None):
    separate = full_finished_mix(found)
    groups = {group: [] for group in FINISHED_GROUPS}
    orders = defaultdict(set)
    for item in found:
        group = finished_group(item.material, separate)
        groups.setdefault(group, []).append(item)
        orders[item.order].add(group)
    batches = defaultdict(list)
    for batch in planned or ():
        batches[finished_group(batch[0].material, separate)].append(batch)

    entries = []
    for group, items in groups.items():
        label = rule.for_items(items).label if items else "成品 · " + "、".join(group)
        counts = (len({x.order for x in items}), count(items))
        if not items or planned is None:
            entries.append((label, (None, None, counts[1]) if items else (0, 0, 0), "已查到 · 待分批" if items else "无匹配订单", f"已查到 {counts[0]} 单 / {counts[1]} 张，等待汇总" if items else ""))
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
            entries.append((label, (0, 0, counts[1]), "本轮未入批", detail))
        for number, batch in enumerate(batches[group], 1):
            name = rule.for_items(batch).label
            if len(batches[group]) > 1:
                name += f" · 第 {number} 批"
            if row_map is not None:
                row_map[id(batch)] = len(entries)
            entries.append((name, (len({x.order for x in batch}), count(batch), counts[1] if number == 1 else "同上"),
                            "已计划", detail))
    return entries


def production_detail(found, selected, moved, waiting, blocked, merged, now, manual, checks, rule):
    """每个未入批条码只计一个原因，缺件以整单核对结果为准。"""
    reasons = defaultdict(int)
    gaps = {}
    for x in found:
        if x.partial and x.order not in merged:
            gaps[x.order] = checks.get(x.order) or f"订单 {x.order} · {x.exclusion}"
    details = []
    for x in found:
        if x.code in selected:
            continue
        if x.code in moved:
            reason = "已转独立批"
        elif x.code in blocked:
            reason = "已处理或锁定"
        elif x.order in gaps:
            reason = "整单件数未核齐"
        elif not x.ok and not (x.partial and x.order in merged):
            reason = "状态核对未通过"
            details.append(f"条码 {x.code} · {x.exclusion or '接口核对未通过'}")
        elif held_model(x, now):
            reason = "裁剪有图暂缓至 10:30"
        elif x.code in waiting:
            reason = "超出手动选量" if manual else f"未满最低 {rule.minimum} 张"
        else:
            reason = "同单其他条码未通过"
        reasons[reason] += x.qty
    total = count(found)
    note = f"查询 {total} 张，计划 {total-sum(reasons.values())} 张。"
    note += "；".join(f"{key}（{n} 张）" for key,n in reasons.items())
    if gaps:
        note += f"。涉及 {len(gaps)} 个件数未核齐的订单。"
    status = next(iter(reasons)) if len(reasons)==1 else "未入批，点击查看原因"
    return status, "\n".join([note, *gaps.values(), *details])


def select_batches(batches, rules, selection, now):
    """保留原批次边界和同批同单分组，调整顺序时只接受原计划的排列。"""
    if sorted(i for i, _ in selection) != list(range(len(batches))):
        raise ValueError("计划顺序不完整或重复")
    picked, omitted = [], []
    for i, limit in selection:
        index, batch = batches[i]
        rule = rules[index]
        if type(limit) is not int or not 0 <= limit <= count(batch):
            raise ValueError("计划张数超出范围")
        groups = defaultdict(list)
        for x in batch:
            groups[x.order].append(x)
        keep = set()
        for order, group in groups.items():
            if count(group) <= limit:
                limit -= count(group)
                keep.add(order)
        active = [x for x in batch if x.order in keep]
        if active and count(active) < count(batch) and count(active) < rule.minimum and now.strftime("%H:%M") < rule.cutoff:
            active = []
            keep.clear()
        if active:
            picked.append((index, active if len(active) != len(batch) else batch))
        omitted.extend(x for x in batch if x.order not in keep)
    return picked, omitted


class Worker(QThread):
    options_ready = Signal(str, object)
    web_request = Signal(object)
    message = Signal(str)
    layout_verified = Signal(str, str)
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
    recovery_done = Signal(bool, str)
    review_plan = Signal(object)
    sync_ready = Signal(object, str)
    audited_ready = Signal(str)

    def __init__(self, root):
        super().__init__()
        self.confirm_seconds = 0
        self.factory_id = ""
        self._simulated = {}
        self.deadline = None
        self.scheduled = False
        self.batch_rows = {}
        self.unread_batches = 0
        self.reduced_batches = 0
        self.skipped_batches = 0
        self.verified_codes = set()
        self.held_orders = set()
        self.verified_orders = set()
        self.root = root
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.reply = threading.Event()
        self.closing = threading.Event()

    @property
    def simulated(self):
        return self._simulated.setdefault(self.factory_id, set())

    @simulated.setter
    def simulated(self, value):
        self._simulated[self.factory_id] = value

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
        self.erp.layout_verified = self.layout_verified.emit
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
            if args[0] == "shops":
                try:
                    self.erp.login()
                    data = self.erp.call("shops")
                    self.erp.ensure_scope()
                except Exception as ex:
                    data = {"error": str(ex)[:140]}
                self.options_ready.emit(args[1], data)
                continue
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
            if args[0] == "audited":
                _, scope, api_key = args
                try:
                    message = self.sync_audited(scope, api_key)
                except Exception as ex:
                    message = "同步失败 · " + str(ex).replace(api_key, "***")[:160]
                self.audited_ready.emit(message)
                continue
            if args[0] == "recover":
                try:
                    result = self.recover(*args[1:])
                except Exception as ex:
                    self.recovery_done.emit(False, "未解锁 · " + str(ex)[:200])
                else:
                    self.recovery_done.emit(True, result)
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
                    self.expired = True
                    self.message.emit("已到任务截止时间，剩余订单等待后续任务")
                    self.summary.emit("任务截止，未提交剩余批次")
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

    def recover(self, record, scope):
        data = json.loads(record[4])
        expected = {x["code"]: x["order"] for x in data["items"]}
        if (not scope or not scope[0] or data.get("factory") != scope[0]
                or not expected or len(expected) != len(data["items"])
                or (record[2] != "待核实" and (record[2] not in ("已核实", "已创建后解散") or not record[3]))):
            raise ValueError("请核对工厂、原批次号及条码")
        self.erp.login()
        if (self.erp.scope["factory"], tuple(self.erp.scope["dates"])) != scope:
            raise ValueError("工厂或推单日期已变化")
        if record[2] == "待核实":
            batch = [SimpleNamespace(order=o, code=c) for c, o in expected.items()]
            number = factory_lookup.verify(self.erp, batch)
            self.erp.ensure_scope()
            self.check()
            self.store.finish(record[0], number, "工厂端复核")
            return f"全部条码与订单匹配，已核实批次 {number}，保留防重复锁。"
        # 重新读取审核页，核对未审核状态；再独立按主订单号逐码检查批次字段。
        found = self.erp.query(Rule(**data["rule"]))
        ready = {x.code for x in found if (x.ok or x.partial) and expected.get(x.code) == x.order}
        if ready != expected.keys():
            raise ValueError(f"原批次 {len(expected)} 码，仅 {len(ready)} 码匹配待审订单，请检查推单日期和订单状态")
        rows = factory_lookup.lookup(self.erp, expected.values(), expected)
        for code, order in expected.items():
            if code not in rows or rows[code][0]["tid"] != order or not api.available(rows[code]):
                raise ValueError(f"条码 {code} 缺失、归属改变、仍有批次或状态异常")
        self.erp.ensure_scope()
        self.check()
        self.store.release_dissolved(record, ready)
        return f"已核对并解锁 {len(ready)} 个条码。请重新查询，不会自动提交。"

    def sync_audited(self, scope, key):
        now = datetime.now()
        def check():
            if self.closing.is_set() or self.stop.is_set() or datetime.now().date() != now.date():
                raise InterruptedError("同步已中止或跨日，请重新查询")
        def verify_scope():
            current, _ = self.erp.inspect()
            if (current["factory"], tuple(current["dates"])) != scope:
                raise ConnectionLost("工厂或推单日期变化，取消同步")
        verify_scope()
        stats = {}
        rows = api.fetch(key, now, check, audited=True, stats=stats)
        batches = [str(info.get("batchNo") or "").strip() for _, _, info, _ in rows.values()]
        batches = [no for no in batches if no]
        verify_scope()
        check()
        matched = self.store.sync_audited(datetime.now(), scope[0], rows)
        return (f"{now:%m-%d %H:%M} · 工厂 {scope[0]} · API 返回 {stats.get('orders', 0)} 单、{len(rows)} 个条码，"
                f"有批次号 {len(batches)} 个条码（{len(set(batches))} 批），"
                f"匹配本机今日记录 {matched} 个（含已核实）。待核实锁定保持不变。")

    def sync_batches(self, jobs, key):
        """按记录日期只读查询已审单，用同批条码反查 batchNo 并回填，不写订单状态。"""
        def check_sync():
            # 上轮停止标记只对建批有效。关闭程序时仍应停止分页查询。
            if self.closing.is_set():
                raise InterruptedError("窗口已关闭")

        days = {}
        for job, ts, codes in jobs:
            days.setdefault(ts[:10], []).append((job, codes))
        ready, notes = [], []
        for day, group in days.items():
            try:
                rows = api.fetch(
                    key, datetime.strptime(day, "%Y-%m-%d"), check_sync, audited=True
                )
            except InterruptedError:
                raise
            except Exception as ex:
                notes.append(f"{day} 查询失败 · {str(ex)[:100]}")
                continue
            self.message.emit(f"同步批次号 · {day} 已审单 {len(rows)} 个条码")
            for job, codes in group:
                try:
                    no = api.verify_codes(codes, rows)
                except ValueError as ex:
                    notes.append(f"记录 {job} · {ex}，未回填")
                else:
                    ready.append((job, no))
        self.sync_ready.emit(ready, "；".join(notes))

    def execute(self, action, rules, mode, key, urgent, factory=None, choose=False,
                morning_minimum=0, deadline="", scheduled=False, extra_preview=False, expected_scope=None):
        start = time.monotonic()
        self.confirm_seconds = 0
        try:
            self.expected_scope = expected_scope
            self.preview_cancelled = False
            if extra_preview:
                # 临时模拟可重复查看同一批条码，不消耗调度的去重记录。
                previous, self._simulated = self._simulated, {}
                try:
                    return self._execute(action, rules, 0, key, urgent, factory, choose, 0, "", False)
                finally:
                    self._simulated = previous
            return self._execute(action, rules, mode, key, urgent, factory, choose, morning_minimum, deadline, scheduled)
        finally:
            if action in ("run", "morning", "node"):
                elapsed = time.monotonic() - start
                self.message.emit(f"本轮用时 {elapsed:.1f} 秒 · 等待人工 {self.confirm_seconds:.1f} 秒 · 其余 {elapsed-self.confirm_seconds:.1f} 秒")

    def _execute(self, action, rules, mode, key, urgent, factory, choose, morning_minimum, deadline, scheduled):
        log = self.message.emit
        now = datetime.now()
        self.waiting_morning = False
        self.scheduled = scheduled
        self.deadline = (now.replace(hour=int((deadline or MORNING_END)[:2]),
                                     minute=int((deadline or MORNING_END)[3:]), second=0, microsecond=0)
                         if morning_minimum or deadline else None)
        self.expired = False
        self.plan_detail = ""
        self.skipped_batches = 0
        self.reduced_batches = 0
        self.verified_codes.clear()
        self.held_orders.clear()
        self.verified_orders.clear()
        if action == "login":
            self.erp.login()
            if "已登录" not in self.refresh_session():
                log("请在软件内完成登录。软件会自动检测当前页面。")
            return
        if action == "test":
            if not key:
                self.erp.login()
                self.erp.call("factoryLookup", kind="ready", values=[])
                for rule in rules:
                    if not rule.enabled:
                        continue
                    self.check()
                    items = self.erp.query(rule, factory_lookup.FactoryRows())
                    if items:
                        held = sum(x.exclusion.startswith(factory_lookup.MISSING) for x in items)
                        if held:
                            self.api_state.emit(f"工厂端缺码，暂缓 {held} 张")
                            log(f"只读测试 · {rule.label} · 缺码整单暂缓 {held} 张，未勾选或提交")
                            return
                        self.api_state.emit(f"工厂端已核对 {len(items)} 码")
                        log(f"只读测试 · {rule.label} · 已核对 {len(items)} 码，状态及件数通过 {sum(x.ok for x in items)} 码，未勾选或提交")
                        return
                self.api_state.emit("无待审样本")
                log("工厂端只读测试未找到待审样本，尚未验证订单查询")
                return
            self.lookup(
                key,
                now,
                self.erp.inspect()[1] if "已登录" in self.refresh_session() else None,
            )
            return
        if action == "node":
            mode = 0
        blocked = self.store.blocked()
        live = action != "demo"
        if live and mode and self.store.pending():
            raise ValueError("有待核实批次，请先到记录页处理")
        use_factory = live and mode and not key
        if use_factory and not isinstance(self.erp, ConnectedERP):
            raise ValueError("免 Key 核验需要内置工厂端登录")
        period = None
        failed = 0
        self.unread_batches = 0
        checks = {}
        production = []
        excluded_orders = []
        merged = set()
        conflicts = set()
        if live:
            items = []
            if isinstance(self.erp, ConnectedERP):
                self.erp.login()
                if factory and self.erp.scope["factory"] != factory:
                    raise ConnectionLost("启动建批绑定的工厂不一致")
                self.factory_id = self.erp.scope["factory"]
                if self.expected_scope and (self.factory_id, tuple(self.erp.scope["dates"])) != self.expected_scope:
                    raise ConnectionLost("工厂或推单日期与启动时不符，已停止，请重新确认")
                self.erp.verified_parts = self.store.verified_parts(self.factory_id)
                period = self.erp.period
                log(
                    f"绑定工厂 {self.erp.scope['factory']} · {period[0]} 至 {period[1]}"
                )
            if not mode:
                if action == "morning" and not morning_minimum:
                    self.simulated.clear()
                if action in ("node", "run"):
                    blocked.update(self.simulated)
            rows = self.lookup(key, now, period) if key else None
            if use_factory:
                log("使用已登录工厂端查询订单和批次，正式提交前逐码核对")
                self.api_state.emit("工厂网页登录核验")
                rows = factory_lookup.FactoryRows()
            if rows == {} and not mode:
                log("接口无可用条码，本轮仅做网页模拟，张数未经接口核对。")
            results = {}
            rules = [x for x in rules if x.enabled]
            sources = rules.copy()
            phase_start = 0
            gallery_root = self.store.get("morning_gallery", "") if action == "morning" else ""
            if action == "morning" and not gallery_root:
                log("早班标准单件未核图 · 可在早班规则中设置图库目录")

            def requery(indices):
                if isinstance(self.erp, ConnectedERP):
                    self.erp.partner_cache = {}
                    self.erp.preview_finished = None
                current = self.lookup(key, now, period) if key else None
                if use_factory:
                    current = factory_lookup.FactoryRows()
                fresh = {}
                for index in indices:
                    self.check()
                    if self.deadline and datetime.now() >= self.deadline:
                        raise MorningEnded
                    try:
                        fresh[index] = self.erp.query(sources[index], current)
                    except ValueError as ex:
                        log(f"条码复查失败 · {sources[index].label} · {ex}")
                        fresh[index] = []
                return fresh

            def reconcile_phase():
                phase = {j:v for j,v in results.items() if j >= phase_start}
                previous = {j:v for j,v in results.items() if j < phase_start}
                missing = {x.order:x.exclusion for found in phase.values() for x in found
                           if x.exclusion.startswith(factory_lookup.MISSING)}
                if missing:
                    self.held_orders.update(missing)
                    for j, found in phase.items():
                        phase[j] = [replace(x, ok=False, partial=False, exclusion=missing[x.order])
                                    if x.order in missing else x for x in found]
                conflicts.update(reconcile_barcodes(phase, sources, requery, log, previous, conflicts))
                if action == "morning":
                    gallery.check_gallery(phase, gallery_root, log, self.check)
                    holds = morning_oil_holds(x for found in phase.values() for x in found)
                    for order, reason in holds.items():
                        log(f"订单 {order} · {reason}")
                    for j, found in phase.items():
                        phase[j] = [replace(x, ok=False, partial=False, exclusion=holds[x.order])
                                    if x.order in holds and x.reason != "成品" and (x.ok or x.partial)
                                    else x for x in found]
                results.update(phase)
                current = [x for found in phase.values() for x in found]
                self.store.remember_query(now, self.factory_id, not mode, current,
                                          cross_rule_ready(current, phase), self.held_orders)
                return current
            if morning_minimum:
                if now >= self.deadline:
                    self.waiting_morning = True
                    return
                log("检测任务可建批订单")
                probe = {}
                for index, rule in enumerate(rules):
                    self.check()
                    if datetime.now() >= self.deadline:
                        self.waiting_morning = True
                        return
                    try:
                        probe[index] = self.erp.query(rule, rows if rows or mode else None)
                    except IncompleteList as ex:
                        log(f"任务检测跳过 {rule.label} · {ex}")
                reconcile_barcodes(probe, sources, requery, log)
                gallery.check_gallery(probe, gallery_root, log, self.check)
                candidates = [x for found in probe.values() for x in found]
                ready, _, _ = plan(candidates, rules.copy(), now, urgent, blocked, period)
                total = len({x.order for _, batch in ready for x in batch})
                if datetime.now() >= self.deadline:
                    self.waiting_morning = True
                    return
                if total < morning_minimum:
                    self.waiting_morning = True
                    message = f"任务可建批 {total}/{morning_minimum} 单，等待下次检查"
                    log(message)
                    self.summary.emit(message)
                    return
                if action == "morning" and not mode:
                    self.simulated.clear()
                log(f"任务达到 {total} 单，重新核对并分批")
            # 只有生产全部排在成品前时才提前执行生产。交错排序须先统一核单，按列表顺序执行一次。
            boundary = next((i for i, r in enumerate(sources) if r.finished_kind), len(sources))
            staged = action == "morning" and mode and boundary > 0 and all(r.finished_kind for r in sources[boundary:])
            for i, r in enumerate(sources):
                if self.deadline and datetime.now() >= self.deadline:
                    raise MorningEnded
                if staged and i == boundary:
                    items = reconcile_phase()
                    phase_start = i
                    notes = {}
                    production, _, excluded_orders = plan(
                        items, rules, now, urgent, blocked, period, notes=notes
                    )
                    self.remember_plan(now, items, production, notes, mode)
                    self.show_batch_plan(production, rules, results)
                    self.process_batches(production, rules, mode, key, now, period, live)
                    self.check()
                    items = []
                    log("早班生产处理结束，查询货架成品")
                    if key:
                        rows = self.lookup(key, now, period)
                self.erp.counts = None
                self.result.emit(i, None, "查询中", "")
                log("查询 · " + r.label)
                query_start = time.monotonic()
                try:
                    if mode:
                        try:
                            found = self.erp.query(r, rows)
                        except api.MissingBarcodes as missing:
                            log(f"{missing} 正在按原推单日期复查接口和网页。")
                            self.check()
                            rows = self.lookup(key, now, period)
                            self.check()
                            found = self.erp.query(r, rows)
                    elif isinstance(self.erp, ConnectedERP):
                        found = self.erp.query(r, rows or None, preview=True)
                    else:
                        found = self.erp.query(r, rows or None)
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
                    self.result.emit(i, None, status, reason)
                    if (mode and not isinstance(ex, IncompleteList)) or isinstance(ex, (InterruptedError, ConnectionLost)):
                        raise
                    failed += 1
                    log("该规则跳过 · " + self.erp.diagnosis(ex))
                    if "已登录" not in self.refresh_session():
                        raise RuntimeError("请检查工厂端登录状态" if self.last_state == "待登录" else "请确认订单审核页和推单日期后重试")
                    continue
                actual = r if r.grouped_finished else r.for_items(found)
                if actual != r:
                    rules[i] = r = actual
                    self.actual_rule.emit(i, r.label)
                    log("本轮实际命中 · " + r.label)
                log(
                    f"网页核对通过 {sum(x.ok for x in found)} 条，排除 {sum(not x.ok for x in found)} 条 · 查询 {time.monotonic()-query_start:.1f} 秒"
                )
                held = sum(held_model(x, now) for x in found)
                if held:
                    log(f"10:30 前仅暂缓裁剪有图 {held} 张，同单其他条码继续核对")
                for x in found:
                    if not x.ok:
                        log(f"订单 {x.order} · 条码 {x.code} · {x.exclusion or '接口状态或整单件数未通过'}")
                results[i] = found
                if r.grouped_finished:
                    self.finished_rows.emit(i, finished_display(r, found))
                    continue
                if found:
                    self.result.emit(i, (None, None, count(found)), "已查到 · 待分批", f"已查到 {count(found)} 张，等待其余规则查完后汇总整单")
                else:
                    self.result.emit(i, (0, 0), "无匹配订单", str(self.erp.empty_reason or "筛选后无匹配订单"))
            items = reconcile_phase()
            enabled = [r for r in rules if r.enabled]
            for order, parts, state, seen, totals in cross_rule_orders(results):
                labels = "；".join(f"{enabled[j].label}：{', '.join(part)}" for j, part in parts.items())
                layouts = {enabled[j].layout for j in parts}
                outcome = "按生产和成品分别核对" if len(layouts) == 2 else "按同类整单核对"
                info = f"订单 {order} · {state} {seen}/{'、'.join(map(str, totals))} · {labels} · {outcome}"
                log(info)
                checks[order] = info
            merged = cross_rule_ready(items, results)
            if merged:
                log(
                    f"跨规则已找齐 {len(merged)} 单，生产与货架成品分别成批，同排版的材质各自拆批 · "
                    + "、".join(sorted(merged))
                )
        else:
            mode = 0
            items = demo(now)
            results = {}
            for i, r in enumerate(x for x in rules if x.enabled):
                matched = [x for x in items if r.matches(x)]
                results[i] = matched
                if not matched:
                    self.result.emit(i, (0,0), "无匹配订单", "示例数据")
        self.check()
        # 全轮只判断一次，避免已模拟条码、手选上限或分批改变成品分组。
        separate = full_finished_mix(items)
        if action in ("node", "run") and not mode:
            # 已模拟的同单条码仍用于件数核对，但不阻塞 10:30 后的剩余条码。
            items = [x for x in items if x.code not in self.simulated]
        limits = None
        if mode == 0 and choose and action == "run":
            rules = [replace(r, minimum=1) for r in rules]
            available, _, _ = plan(items, rules, now, urgent, blocked, period, merged=merged, separate=separate)
            counts = defaultdict(int)
            labels = defaultdict(list)
            for index, batch in available:
                key_id = batch_key(index, rules[index], batch[0], separate)
                counts[key_id] += count(batch)
                labels[key_id].extend(batch)
            entries = []
            for key_id, total in counts.items():
                index = key_id[0] if isinstance(key_id, tuple) else key_id
                entries.append((key_id, rules[index].for_items(labels[key_id]).label, total))
            if counts:
                self.reply.clear()
                self.limits = None
                started = time.monotonic()
                self.quantities.emit(entries)
                while not self.reply.wait(0.2):
                    self.check()
                self.confirm_seconds += time.monotonic() - started
                if self.limits is None:
                    self.preview_cancelled = True
                    raise InterruptedError("取消数量选择")
                limits = self.limits
        notes = {}
        batches, waiting, skipped = plan(
            items, rules, now, urgent, blocked, period, limits, merged, separate=separate, notes=notes
        )
        if live:
            self.remember_plan(now, items, batches, notes, mode)
        if mode == 1 and choose and action == "run" and not scheduled and batches:
            self.selection = None
            self.reply.clear()
            started = time.monotonic()
            self.review_plan.emit((batches, rules, now))
            while not self.reply.wait(0.2):
                self.check()
            self.confirm_seconds += time.monotonic() - started
            self.check()
            if self.selection is None:
                notes.update({x.code: "未入批 · 已取消本轮计划" for _, b in batches for x in b})
                self.remember_plan(now, items, [], notes, mode)
                raise InterruptedError("取消本轮计划，未提交")
            picked, omitted = select_batches(batches, rules, self.selection, now)
            waiting.extend(omitted)
            notes.update({x.code: "未入批 · 本轮计划手动排除或未达最低张数" for x in omitted})
            batches = picked
            self.remember_plan(now, items, batches, notes, mode)
            limits = {}
        remaining = batches
        if action in ("run", "node", "demo"):
            self.show_batch_plan(batches, rules, results, now, blocked, merged, waiting,
                                 limits is not None, checks)
            for i, rule in enumerate(rules):
                if not rule.grouped_finished:
                    continue
                groups = defaultdict(set)
                for x in results.get(i, []):
                    groups[x.order].add(finished_group(x.material, separate))
                for order, group_set in groups.items():
                    if len(group_set) > 1:
                        log(f"成品订单 {order} 跨材质组，暂缓以免拆单")
                if i in results:
                    row_map = {}
                    entries = finished_display(rule, results[i], [b for j, b in batches if j == i],
                                               blocked, now, merged, limits is not None, row_map)
                    for batch_id, row in row_map.items():
                        self.batch_rows[batch_id] = (i, row, entries)
                    self.finished_rows.emit(i, entries.copy())
        if action == "morning":
            self.show_batch_plan(remaining, rules, {i:v for i,v in results.items() if i >= phase_start})
            batches = production + remaining
            skipped.extend(excluded_orders)
            sizes = ["、".join(str(count(b)) for j, b in batches if j == i) or ("无" if i in results else "查询异常")
                     for i in range(len(rules))]
            split = "   ".join(f"{rule.label}：{size}" for rule, size in zip(rules, sizes))
            log("各批张数 · " + split)
        gallery_count = len({x.code for group in results.values() for x in group
                             if x.exclusion.startswith(gallery.PREFIX)})
        gallery_note = f" · 核图未通过 {gallery_count} 张" if gallery_count else ""
        by_order = defaultdict(list)
        for x in items:
            by_order[x.order].append(x)
        short = {order for order in skipped if any(x.partial and not x.ok for x in by_order[order])}
        waiting_merge = {order for order in skipped if order in merged} - short
        other = set(skipped) - short - waiting_merge
        log(
            f"计划 {len(batches)} 批、{sum(count(b) for _, b in batches)} 张   ·   等待 {count(waiting)} 张   ·   "
            f"整单未齐（暂缓）{len(short)} 单   ·   跨规则已齐·未入批 {len(waiting_merge)} 单   ·   "
            f"其他排除 {len(other)} 单"
        )
        self.summary.emit(
            f"计划 {len(batches)} 批、{sum(count(b) for _, b in batches)} 张   ·   等待 {count(waiting)} 张   ·   "
            f"暂缓 {len(short | conflicts)} 单   ·   未入批 {len(waiting_merge)} 单   ·   跳过 {failed} 条规则"
            + (f"   ·   条码冲突暂缓 {len(conflicts)} 单" if conflicts else "")
            + ("   ·   " + split if action == "morning" else "")
            + ("   ·   仅网页核对" if live and not rows else "")
            + gallery_note
        )
        if any(x.deadline is None for x in items):
            log("部分订单无承诺时间，按推送时间排序。")
        self.process_batches(remaining, rules, mode, key, now, period, live,
                             preview_rows=rows if live and not mode and rows else None)
        self.plan_detail = f" · 计划 {len(batches)} 批 {sum(count(b) for _, b in batches)} 张" + gallery_note
        if conflicts:
            self.plan_detail += f" · 条码冲突暂缓 {len(conflicts)} 单"
        if mode:
            planned = {x.code for _, batch in batches for x in batch}
            detail = (f"已核实 {len(self.verified_codes)} 张 · 计划内未提交 {len(planned - self.verified_codes)} 张"
                      f" · 人工跳过 {self.skipped_batches} 批")
            self.plan_detail += " · " + detail
            queried = {x.code for group in results.values() for x in group if x.code}
            unplanned = queried - planned
            unexplained = (planned - queried) | (self.verified_codes - planned)
            detail = (f"查询去重 {len(queried)} 张 · {detail} · 未入计划 {len(unplanned)} 张"
                      f" · 计划或核实超出范围 {len(unexplained)} 张")
            self.summary.emit(detail + gallery_note)
            log(detail)
            if unexplained:
                raise ValueError("对账异常，请检查条码：" + "、".join(sorted(unexplained)[:10]))
        if failed or self.unread_batches or self.reduced_batches:
            message = f"本轮跳过 {failed} 条规则、{self.unread_batches} 个批次"
            if self.reduced_batches:
                message += f"，另有 {self.reduced_batches} 批部分暂缓"
            self.plan_detail += " · " + message
            message += "，详见日志"
            self.summary.emit((detail + " · " if mode else "") + message)
            log(message)
        log("本轮已完成" if mode else "预览完成，未提交审核")

    def remember_plan(self, now, items, batches, notes, mode):
        for _, batch in batches:
            for x in batch:
                notes[x.code] = "未入批 · 已入计划，尚无完成记录"
        self.store.remember_query(now, self.factory_id, not mode, items, held=self.held_orders, notes=notes)

    def show_batch_plan(self, batches, rules, results, now=None, blocked=(), merged=(),
                        waiting=(), manual=False, checks=None):
        self.batch_rows = {}
        moved = {x.code for j, batch in batches if rules[j].split_name for x in batch}
        waiting_codes = {x.code for x in waiting}
        for i, rule in enumerate(rules):
            if rule.grouped_finished:
                continue
            parts = [b for j, b in batches if j == i]
            found = results.get(i, [])
            if not found and not parts:
                continue
            planned = sum(map(count, parts))
            if rule.split_name:
                note = f"独立批 · {rule.split_name} · {rule.materials} · 计划 {planned} 张"
                self.message.emit(note)
            elif rule.morning:
                held = sum(x.qty for x in found if x.exclusion.startswith("早班多件"))
                extra = f" · 防辣椒油形状限制，关联暂缓 {held} 张" if held else ""
                missing = sum(x.qty for x in found if x.exclusion.startswith(gallery.PREFIX))
                if missing:
                    extra += f" · 核图未通过 {missing} 张（详见日志）"
                if not parts:
                    self.result.emit(i, (0,0,count(found)), "本轮未入批", f"查询 {count(found)} 张，计划 0 张" + extra)
                    continue
                note = f"查询 {count(found)} 张，计划 {planned} 张" + extra
            else:
                selected = {x.code for b in parts for x in b}
                reason, note = production_detail(found, selected, moved, waiting_codes,
                                                 blocked, merged, now, manual, checks or {}, rule)
                if not parts:
                    self.result.emit(i, (0,0,count(found)), reason, note)
                    continue
            rows = []
            for n, batch in enumerate(parts, 1):
                name = rule.for_items(batch).label
                if len(parts) > 1 or rule.morning:
                    name += f" · 第{n}/{len(parts)}批"
                queried = "已计入原规则" if rule.split_name and not found else count(found)
                counts = (len({x.order for x in batch}), count(batch), queried if n == 1 else "同上")
                rows.append((name, counts, "已计划", f"本批 {count(batch)} 张。{note}"))
                self.batch_rows[id(batch)] = (i, n-1, rows)
            self.finished_rows.emit(i, rows.copy())

    def batch_status(self, batch, status, detail=""):
        i, n, rows = self.batch_rows[id(batch)]
        name, counts, _, note = rows[n]
        rows[n] = (name, counts, status, note + detail)
        self.finished_rows.emit(i, rows.copy())

    def show_reduced_batch(self, original, active, note):
        self.message.emit(note)
        if id(original) in self.batch_rows:
            i, n, rows = self.batch_rows[id(original)]
            name, counts, _, old = rows[n]
            counts = (len({x.order for x in active}), count(active), *counts[2:])
            rows[n] = (name, counts, "核对中", old + " · " + note)
            self.finished_rows.emit(i, rows.copy())

    def process_batches(self, batches, rules, mode, key, now, period, live, preview_rows=None):
        remaining = sum(count(b) for _, b in batches)
        for pos, (index, b) in enumerate(batches, 1):
            remaining -= count(b)
            self.batch_progress = f"本阶段第 {pos}/{len(batches)} 批 · 本轮已核实 {len(self.verified_codes)} 张 · 后续计划 {remaining} 张"
            self.check()
            displayed = id(b) in self.batch_rows
            active = b
            if self.held_orders:
                active = [x for x in b if x.order not in self.held_orders]
                if len(active) != len(b):
                    r = rules[index]
                    note = f"关联订单暂缓 {count(b)-count(active)} 张"
                    if not active or (count(active) < r.minimum and now.strftime("%H:%M") < r.cutoff):
                        if active:
                            note += f"，其余 {count(active)} 张未达最低 {r.minimum} 张"
                            self.held_orders.update(x.order for x in active)
                        self.store.remember_query(now, self.factory_id, not mode, b, held=self.held_orders)
                        self.message.emit(note)
                        if displayed:
                            self.batch_status(b, "关联暂缓", " · " + note)
                        continue
                    self.store.remember_query(now, self.factory_id, not mode,
                                              (x for x in b if x.order in self.held_orders), held=self.held_orders)
                    self.show_reduced_batch(b, active, note + f"，剩余 {count(active)} 张重新核对")
            try:
                # 原批复查一次。若仍有变化，仅允许缩批一次，并重新走完整核对。
                for attempt in range(3):
                    try:
                        outcome = self.process_one(index, active, rules, mode, key, now, period, live, preview_rows)
                        break
                    except OrderChanged as ex:
                        if attempt == 0:
                            self.message.emit(f"{ex}，尚未勾选，重新查询一次")
                            self.check()
                            continue
                        if attempt == 2 or not ex.orders:
                            raise
                        kept = [x for x in active if x.order not in ex.orders]
                        removed = [x for x in active if x.order in ex.orders]
                        r = rules[index]
                        if not kept or not removed:
                            raise
                        if count(kept) < r.minimum and now.strftime("%H:%M") < r.cutoff:
                            raise OrderChanged(f"{ex}，剩余 {count(kept)} 张未达最低 {r.minimum} 张") from ex
                        self.held_orders.update(ex.orders)
                        self.store.remember_query(now, self.factory_id, not mode, removed,
                                                  notes={x.code:"订单变化，整单暂缓" for x in removed})
                        active = kept
                        note = f"{ex}，整单暂缓 {count(removed)} 张，剩余 {count(active)} 张重新核对"
                        self.show_reduced_batch(b, active, note)
                        self.check()
                if outcome is False:
                    self.skipped_batches += 1
                    self.held_orders.update(x.order for x in active)
                    self.store.remember_query(now, self.factory_id, False, active,
                                              notes={x.code: "人工跳过本批" for x in active})
                    self.message.emit(f"人工跳过本批 {count(active)} 张，已撤销勾选，本轮同单剩余条码暂缓")
                    if displayed:
                        self.batch_status(b, "人工跳过")
                    continue
            except (IncompleteList, OrderChanged, api.SelectionChanged, FilterError) as ex:
                changed = isinstance(ex, (OrderChanged, api.SelectionChanged))
                if isinstance(ex, FilterError) and mode:
                    if displayed:
                        self.batch_status(b, "执行异常", " · " + str(ex))
                    raise
                # 确认期间的变化只有成功撤销勾选后才会到这里。
                self.unread_batches += 1
                if mode or changed:
                    self.held_orders.update(x.order for x in active)
                    reason = "筛选异常" if isinstance(ex, FilterError) else ("订单变化" if changed else "列表未读全")
                    self.store.remember_query(now, self.factory_id, not mode, active,
                                              notes={x.code: reason + "，本轮跳过" for x in active})
                detail = f"{rules[index].label} · {ex}，本批跳过 {count(active)} 张"
                self.message.emit(detail)
                status = "筛选异常 · 已跳过" if isinstance(ex, FilterError) else (
                    "订单变化 · 已跳过" if changed else "列表未读全")
                if displayed:
                    self.batch_status(b, status, " · " + detail)
                elif not rules[index].split_name:
                    self.result.emit(index, None, status, detail)
                continue
            except PendingVerification as ex:
                if displayed:
                    self.batch_status(b, "待核实", " · " + str(ex))
                raise
            except MorningEnded:
                if displayed:
                    self.batch_status(b, "任务截止", "")
                raise
            except Exception as ex:
                if displayed:
                    self.batch_status(b, "模拟异常" if not mode else "执行异常", " · " + str(ex))
                raise
            if len(active) != len(b):
                self.reduced_batches += 1
            if displayed:
                status = "示例" if not live else ("已模拟" if not mode else "已核实")
                self.batch_status(b, status if len(active) == len(b) else status + " · 部分暂缓")

    def process_one(self, index, b, rules, mode, key, now, period, live, preview_rows=None):
        log = self.message.emit
        if self.deadline and datetime.now() >= self.deadline:
            raise MorningEnded
        r = rules[index].for_items(b)
        label = r.label
        desc = f"{label}  ·  {r.layout}  /  {count(b)} 张，{len(set(x.order for x in b))} 单"
        log(desc)
        if mode == 0:
            if live:
                # 模拟也走完整勾选与排版，但绝不调用 submit（页面层另有 allowSubmit 硬闸）。
                self.erp.prepare(r, b, preview_rows)
                log("模拟已勾选条码并设置排版，未提交审核")
            try:
                self.store.record(r, b, "模拟" if live else "演示", factory=self.factory_id if live else None)
            finally:
                if live:
                    self.erp.release(b)
            if live and (r.node or r.morning):
                self.simulated.update(x.code for x in b)
            return
        self.check()
        if key:
            rows = api.fetch(key, now, self.check, period=period)
        else:
            self.erp.ensure_scope()
            self.erp.call("factoryLookup", kind="ready", values=[])
            rows = factory_lookup.FactoryRows()
        until = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if not self.scheduled and r.morning and shift_action(now) == "morning":
            until = datetime.combine(now.date(), datetime.strptime(MORNING_END, "%H:%M").time())
        self.confirm_until = min(until, self.deadline or until)
        self.erp.submit_until = self.confirm_until
        started = time.monotonic()
        self.erp.prepare(r, b, rows)
        prepared = time.monotonic() - started
        job = None
        try:
            self.check_prepared(now, r)
            if mode == 1:
                self.decision = "stop"
                self.reply.clear()
                partial = self.verified_orders.intersection(x.order for x in b)
                if partial:
                    desc += "\n注意：以下订单已有部分条码建批，跳过不会撤回已建批部分：" + "、".join(sorted(partial)[:5])
                started = time.monotonic()
                self.ask.emit(
                    getattr(self, "batch_progress", "") + "\n" + desc + f"\n工厂 {self.factory_id} · 已核对 {len(b)} 个条码及排版"
                    + "\n\n" + "\n".join(f"{x.order}  /  {x.code}  /  {x.qty} 张" for x in b)
                )
                while not self.reply.wait(0.2):
                    self.check_prepared(now, r)
                self.confirm_seconds += time.monotonic() - started
                self.check_prepared(now, r)
                if self.decision == "skip":
                    return False
                if self.decision != "submit":
                    raise InterruptedError("取消本轮提交")
            started = time.monotonic()
            if not key:
                self.check_prepared(now, r)
                fresh = factory_lookup.lookup(self.erp, (x.order for x in b),
                                              {x.code:x.order for x in b if x.reason == "单件" and x.order_total == 1})
                self.erp.ensure_scope()
                api.recheck_selection(b, rows, fresh)
            elif mode == 1:
                fresh = api.fetch(key, now, lambda: self.check_prepared(now, r), period=period)
                api.recheck_selection(b, rows, fresh)
            self.check_prepared(now, r)
            job = self.store.record(r, b, factory=self.factory_id)
        finally:
            # 一旦进入待核实状态，不得把可能已经提交的批次当作未提交清理。
            if job is None:
                try:
                    self.erp.release(b)
                except Exception as ex:
                    raise RuntimeError(f"撤销失败，请人工核对 ERP 剩余勾选：{ex}") from ex
        checked = time.monotonic() - started
        started = time.monotonic()
        try:
            no = self.erp.submit(b, key)
        except NotSubmitted:
            self.store.finish(job, "")
            log("确认未点击审核，本批已解除锁定")
            try:
                self.erp.release(b)
            except Exception as ex:
                raise RuntimeError(f"未提交，撤销勾选失败，请人工核对：{ex}") from ex
            raise
        self.store.finish(job, no, "程序建批")
        if isinstance(self.erp, ConnectedERP):
            for x in b:
                if x.reason in ("多件", "成品") and x.order_total:
                    self.erp.verified_parts[x.reason].setdefault(x.order, {})[x.code] = x.order_total
        self.verified_codes.update(x.code for x in b)
        self.verified_orders.update(x.order for x in b)
        log("已核实批次 " + no)
        log(f"勾选及排版 {prepared:.1f} 秒 · 提交前复查 {checked:.1f} 秒 · 提交及核验 {time.monotonic()-started:.1f} 秒")

    def check_prepared(self, now, rule):
        current = datetime.now()
        if self.deadline and current >= self.deadline:
            raise MorningEnded
        if (now.date() != current.date() or self.pause.is_set() or self.stop.is_set()
                or (not self.scheduled and rule.morning and shift_action(now) == "morning"
                    and shift_action(current) != "morning")):
            raise InterruptedError("计划失效，请重新运行")
