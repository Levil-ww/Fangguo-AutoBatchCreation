from dataclasses import dataclass, asdict, replace
from datetime import datetime, timedelta
from collections import defaultdict
import sqlite3, json


FINISHED_GROUPS = (("防辣椒油", "吸水皮革", "双面格"), ("定制", "有机硅"))
MIXED_MATERIALS = ("镜面皮革", "镜面皮革卷材", "pu防水")


def full_finished_mix(items):
    present = {x.material.lower() for x in items if x.reason == "成品"}
    return all(m in present for m in MIXED_MATERIALS)


def finished_group(material, separate=False):
    if material.lower() in MIXED_MATERIALS:
        return MIXED_MATERIALS if separate else FINISHED_GROUPS[0]
    return next((group for group in FINISHED_GROUPS if material in group), (material,))


DEFAULT_OIL_SHOPS = "淘宝/黑白之恋旗舰店"
DEFAULT_OIL_WORDS = "弧形,大弧形,小弧形,扇形"


def independent_rules(store=None):
    """旧版单条配置只作首次默认值。空列表表示用户已删除全部规则。"""
    saved = store.get("independent_rules", None) if store else None
    if saved is not None:
        return saved
    old = store.get("oil_split", {}) if store else {}
    shops = old.get("shops", DEFAULT_OIL_SHOPS)
    return [dict(name="防辣椒油特殊款", material="防辣椒油", enabled=bool(shops),
                 shops=shops or DEFAULT_OIL_SHOPS, words=old.get("words") or DEFAULT_OIL_WORDS)]


def matches_split(spec, material, code):
    return (spec["material"] == material and
            (not spec["words"] or any(word in code for word in spec["words"].split(",") if word)))


@dataclass
class Rule:
    reason: str = "单件"
    materials: str = "双面格"
    colors: str = "标准"
    target: int = 100
    minimum: int = 30
    cutoff: str = "17:00"
    exceed: bool = False
    enabled: bool = True
    morning: bool = False
    node: bool = False
    finished_kind: str = ""

    batch_materials: str = ""
    oil_shops: str = DEFAULT_OIL_SHOPS
    oil_words: str = DEFAULT_OIL_WORDS
    independent_oil: bool = False  # 兼容旧版保存的普通规则
    splits: list | None = None
    split_name: str = ""
    review_materials: str = ""
    split_minimum: int = 30  # 早班单件主动均分时每批最低张数，不限制整批放行

    @property
    def allows_splits(self):
        return not self.morning and self.reason != "成品"

    @property
    def active_splits(self):
        if not self.allows_splits:
            return []
        if self.splits is None:
            return [dict(independent_rules()[0], shops=self.oil_shops, words=self.oil_words)] if self.oil_shops else []
        return [spec for spec in self.splits if spec["enabled"]]

    @property
    def grouped_finished(self):
        return self.reason == "成品" and self.node and not self.morning

    @property
    def label(self):
        if self.split_name:
            return f"独立批 · {self.split_name} · {self.reason}"
        if self.grouped_finished:
            return "成品 · " + (self.batch_materials or "按材质分组")
        if (self.morning or self.node) and self.reason == "成品":
            return " · ".join(filter(None, ("成品", self.finished_kind)))
        return " · ".join(filter(None, (self.reason, self.materials, (self.colors or "不限颜色") if self.morning else "")))

    @property
    def layout(self):
        return "货架成品" if self.reason == "成品" else "生产"

    @property
    def reasons(self):
        """规则选中的挂起原因集合，MIXED_KIND 表示同时选中单件和多件。"""
        return reason_set(self.reason)

    def for_items(self, items):
        if self.grouped_finished and items:
            present = {x.material for x in items}
            separate = full_finished_mix(items)
            names = defaultdict(list)
            for m in sorted(present):
                group = finished_group(m, separate)
                order = group + MIXED_MATERIALS if group == FINISHED_GROUPS[0] else group
                names[group].append((order.index(m.lower() if m.lower() in MIXED_MATERIALS else m), m))
            labels = ["、".join(m or "未标注材质" for _,m in sorted(names[group]))
                      for group in sorted(names, key=group_priority)]
            return replace(self, batch_materials=" / ".join(labels))
        if self.reason == "成品" or not items:
            return self
        present = {x.material for x in items}
        names = [m for m in self.materials.split(",") if m in present]
        reason = self.reason
        if reason == MIXED_KIND and len({x.reason for x in items}) == 1:
            reason = items[0].reason
        if not names:
            return self
        review = self.review_materials
        if not review and any(spec["material"] in self.materials.split(",") for spec in self.active_splits):
            review = self.materials
        return replace(self, reason=reason, materials=",".join(names), review_materials=review)

    def matches(self, x):
        if (self.morning or self.node) and self.reason == "成品":
            return x.reason == "成品" and (not self.finished_kind or x.kind == self.finished_kind)
        return (
            x.reason in self.reasons
            and x.material in self.materials.split(",")
            and (self.node or (self.morning and not self.colors) or x.color in self.colors.split(","))
        )


@dataclass(frozen=True)
class Item:
    order: str
    code: str
    reason: str
    material: str
    color: str
    qty: int
    pushed: datetime
    deadline: datetime | None = None
    ok: bool = True
    kind: str = ""
    model: str = ""
    exclusion: str = ""
    order_total: int | None = None
    partial: bool = False  # 只差本筛选可见条码，状态与接口核验已通过
    product_code: str = ""
    split_name: str = ""


def cross_rule_orders(results):
    """Compare complete barcodes across successful queries without mixing layouts."""
    orders = defaultdict(dict)
    for index, items in results.items():
        for x in items:
            orders[x.order].setdefault(index, {})[x.code] = x.order_total
    for order, parts in orders.items():
        if len(parts) < 2:
            continue
        codes = {code for part in parts.values() for code in part}
        totals = {n for part in parts.values() for n in part.values() if n is not None}
        if not totals:
            continue
        if totals == {len(codes)}:
            state = "跨规则已找齐"
        elif len(totals) == 1 and len(codes) < next(iter(totals)):
            state = "跨规则仍缺条码"
        else:
            state = "跨规则件数冲突"
        yield order, parts, state, len(codes), sorted(totals)


def cross_rule_ready(items, results):
    """跨规则已找齐的整单放宽为可分批，口径由「本筛选整单齐」改为「跨规则整单齐」。
    只认仅因本筛选缺码的明细：任一明细带状态异常或接口锁单时整单不放宽。
    放宽后仍由 plan 按 (订单号, 是否成品) 分组，生产与货架成品不会进入同一批。"""
    complete = {
        order
        for order, _, state, _, _ in cross_rule_orders(results)
        if state == "跨规则已找齐"
    }
    groups = defaultdict(list)
    for x in items:
        groups[x.order].append(x)
    return {order for order in complete if all(x.ok or x.partial for x in groups[order])}


def held_model(x, now):
    return (now.hour, now.minute) < (10, 30) and x.model.strip() == "裁剪有图"


MIXED_KIND = "单件和多件"
PRODUCTION_KINDS = ("单件", "多件")
OIL = "防辣椒油"


def morning_oil_holds(items):
    """早班生产多件按整单暂缓，不依赖店铺筛选或独立批开关。"""
    holds = {}
    for x in items:
        if x.reason != "多件" or x.material != OIL:
            continue
        if any(word in x.product_code or word in x.model for word in ("弧形", "扇形")):
            holds[x.order] = "早班多件含弧形或扇形防辣椒油，同单生产条码暂缓"
        elif not x.product_code:
            holds.setdefault(x.order, "早班多件防辣椒油编码不全，无法确认形状，同单生产条码暂缓")
    return holds



def reason_set(reason):
    """把单值配置还原成勾选集合，多选沿用既有的 MIXED_KIND 语义。"""
    return set(PRODUCTION_KINDS) if reason == MIXED_KIND else {reason}


def reason_text(reason):
    """规则页的挂起原因，多选按材质列的样式显示成「单件、多件」。"""
    return "、".join(PRODUCTION_KINDS) if reason == MIXED_KIND else reason


def hang_reason(reason):
    """建批记录只记挂起原因本身，材质归类别列。
    兼容老记录里拼过材质的值，例如「成品·吸水皮革、双面格」取「·」前的部分。"""
    return (reason or "").split("·")[0].strip()


def upgrade_mixed_rules(rules):
    """按单多件分别合并独立的小量材质规则，保留停用项和其他组合。"""
    result = list(rules)
    for kind in ("单件", "多件"):
        selected = [r for r in result if r.reason == kind and r.enabled
                    and set(r.materials.split(",")) <= set(MIXED_MATERIALS)]
        if not selected:
            continue
        reserved = {m for r in result if r.reason == kind and r not in selected
                    for m in r.materials.split(",")}
        names = [m for m in MIXED_MATERIALS if m not in reserved]
        if not names:
            continue
        mixed = replace(selected[0], materials=",".join(names), minimum=1)
        index = result.index(selected[0])
        result = [r for r in result if r not in selected]
        result.insert(index, mixed)
    return result


def followup_rules(rules):
    """Resolve overlaps in the configured order before querying the ERP.
    成品规则同样沿用配置的最低张数，建批下限与规则页显示一致。"""
    seen = set()
    result = []
    for r in rules:
        if not r.enabled:
            continue
        finished = r.reason == "成品"
        names = ["成品"] if finished else r.materials.split(",")
        fresh = []
        for name in names:
            key = (r.reason, name.strip())
            if key[1] and key not in seen:
                seen.add(key)
                fresh.append(key[1])
        if fresh:
            result.append(replace(r, node=True, morning=False, colors="", finished_kind="",
                                  materials="" if finished else ",".join(fresh)))
    return result


def production_rules(rules):
    """仅运行时合并 PU 组，保留配置表原有行供编辑。"""
    result = []
    mixed = None
    names = set()
    for r in followup_rules(rules):
        materials = r.materials.split(",")
        selected = set(materials).intersection(MIXED_MATERIALS)
        if not selected:
            result.append(r)
            continue
        rest = [m for m in materials if m not in selected]
        if rest:
            result.append(replace(r, materials=",".join(rest)))
        if mixed is None:
            mixed = replace(r, reason=MIXED_KIND)
            result.append(mixed)
        names.update(selected)
    if mixed:
        mixed.materials = ",".join(m for m in MIXED_MATERIALS if m in names)
    return result


MORNING_END = "08:30"


def shift_action(now):
    return "morning" if now.strftime("%H:%M") < MORNING_END else "run"


def shift_groups(rules):
    active = production_rules(rules)
    normal, mixed = [], []
    for r in active:
        (mixed if r.materials.split(",")[0] in MIXED_MATERIALS else normal).append(r)
    return normal, mixed


def shift_schedule(rules):
    normal, mixed = shift_groups(rules)
    return {"09:00": mixed, "10:30": normal, "11:30": normal,
            "13:00": normal + mixed, "15:00": normal, "16:00": normal + mixed}


class ShiftPlan:
    def __init__(self, now, points, boot, minimum):
        self.day = now.date()
        self.boot = boot
        self.minimum = minimum
        self.probe = now if shift_action(now) == "morning" else None
        self.points = {t: rules for t, rules in points.items()
                       if rules and t >= MORNING_END and self.end(t) >= now.strftime("%H:%M")}

    @staticmethod
    def end(point):
        return "16:10" if point == "16:00" else point

    def take(self, now):
        if now.date() != self.day:
            self.points.clear()
            self.probe = None
            return
        if self.probe:
            if shift_action(now) == "run":
                self.probe = None
            elif now >= self.probe:
                self.probe = None
                return "早班", morning_rules()
        current = now.strftime("%H:%M")
        for point in sorted(self.points):
            if point > current:
                break
            rules = self.points.pop(point)
            if current <= self.end(point):
                return point, rules


def morning_rules():
    production = [("单件", "标准"), ("多件", "")]
    return [
        Rule(reason=kind, colors=colors, materials=material, minimum=1, morning=True)
        for kind, colors in production
        for material in ("吸水皮革", "双面格,防辣椒油")
    ] + [Rule(reason="成品", materials="", colors="", minimum=1, morning=True, finished_kind=k)
         for k in ("单件", "多件")]


def morning_order(groups, priority):
    """同一紧急程度内按材质交错整单，保留每种材质内部的推单顺序。"""
    lanes = defaultdict(list)
    for group in groups:
        material = frozenset(x.material for x in group)
        lanes[priority(group)[0], material].append(group)
    ranked = []
    for (normal, _), lane in lanes.items():
        for i, group in enumerate(lane):
            # 取各组的相对中点，让数量少的材质也能分布到不同批次。
            ranked.append((normal, (i + 0.5) / len(lane), group))
    return [g for _, _, g in sorted(ranked, key=lambda row: row[:2])]


def morning_batches(groups, rule):
    if rule.reason == "单件":
        if any(count(g) != 1 for g in groups):
            raise ValueError("标准单件含多张，请检查单多类型")
        n = len(groups)
        parts = (n + rule.target - 1) // rule.target
        if parts == 1 and n >= 2 * rule.split_minimum:
            parts = 2
        if parts:
            size, extra = divmod(n, parts)
            start = 0
            for i in range(parts):
                end = start + size + (i < extra)
                yield [g[0] for g in groups[start:end]]
                start = end
        return


def count(batch):
    return sum(i.qty for i in batch)


def material_summary(batch):
    """批次明细的材质，按出现顺序去重，用于记录页的「类别」列。缺材质时返回空串。"""
    names = [x.get("material") if isinstance(x, dict) else x.material for x in batch]
    return "、".join(dict.fromkeys(n for n in names if n))


def multi_batches(groups, target):
    """按优先级整单分配，超限时尽量均分，单笔超大的订单独立成批。"""
    sizes = [count(g) for g in groups]
    total = sum(sizes)
    start = 0
    while start < len(groups):
        if total <= target:
            yield [x for g in groups[start:] for x in g]
            return
        if sizes[start] > target:
            yield groups[start]
            total -= sizes[start]
            start += 1
            continue
        if total <= 2 * target:
            # 优先保留连续的订单。无法切成两批时也允许用后面的小单补齐。
            reachable = {sizes[start]: None}
            for i in range(start + 1, len(groups)):
                for previous in list(reachable):
                    size = previous + sizes[i]
                    if size <= target:
                        reachable.setdefault(size, (previous, i))
                if (total + 1) // 2 in reachable:
                    break
            size = min(reachable, key=lambda n: (abs(total - 2*n), -n))
            if total - size <= target:
                first = {start}
                while reachable[size] is not None:
                    size, i = reachable[size]
                    first.add(i)
                for selected in (True, False):
                    yield [x for i in range(start, len(groups)) if (i in first) == selected
                           for x in groups[i]]
                return
        parts = (total + target - 1) // target
        size = 0
        end = start
        while end < len(groups) and size + sizes[end] <= target:
            new = size + sizes[end]
            if size and total - size <= (parts - 1) * target and abs(new*parts-total) > abs(size*parts-total):
                break
            size = new
            end += 1
        yield [x for g in groups[start:end] for x in g]
        total -= size
        start = end


def group_priority(group):
    return (FINISHED_GROUPS.index(group) if group in FINISHED_GROUPS else len(FINISHED_GROUPS), group)


def batch_key(index, rule, item, separate=False):
    return (index, finished_group(item.material, separate)) if rule.grouped_finished else index


def split_independent(pools, rules):
    """按已核对的独立批名称分流，手选数量后的第二次计划复用原规则索引。"""
    indices = {r.split_name: i for i, r in enumerate(rules) if r.split_name}
    for key in list(pools):
        if isinstance(key, tuple):
            continue
        rule = rules[key]
        specs = {s["name"]: s for s in rule.active_splits}
        if rule.split_name or not specs:
            continue
        keep = []
        for group in pools[key]:
            parts = defaultdict(list)
            for x in group:
                spec = specs.get(x.split_name)
                if spec and matches_split(spec, x.material, x.product_code):
                    parts[x.split_name].append(x)
                else:
                    parts[""].append(x)
            if "" in parts:
                keep.append(parts.pop(""))
            for name, part in parts.items():
                if name not in indices:
                    indices[name] = len(rules)
                    rules.append(replace(rule, reason=MIXED_KIND, materials=specs[name]["material"],
                                         colors="", minimum=1, node=True, split_name=name,
                                         review_materials=rule.review_materials or rule.materials))
                pools[indices[name]].append(part)
        pools[key] = keep


def plan(items, rules, now, urgent=60, blocked=(), period=None, limits=None, merged=(), separate=None, notes=None):
    groups = defaultdict(list)
    seen = {}
    conflicts = set()
    for x in items:
        if not x.code or not x.order or x.qty <= 0:
            raise ValueError("订单号、条码或张数异常")
        if x.code in seen:
            if seen[x.code] != x:
                conflicts.update((seen[x.code].order, x.order))
            continue
        seen[x.code] = x
        groups[(x.order, x.reason == "成品")].append(x)
    if separate is None:
        separate = full_finished_mix(seen.values())
    pools = defaultdict(list)
    def explain(group, reason):
        if notes is not None:
            for item in group:
                notes[item.code] = reason

    skipped = sorted(conflicts)
    holds = morning_oil_holds(seen.values()) if any(r.morning for r in rules) else {}
    for (key, finished), g in groups.items():
        if key in conflicts:
            explain(g, "条码冲突，整单暂缓")
            continue
        if not finished and key in holds:
            explain(g, holds[key])
            skipped.append(key)
            continue
        issues = {}
        for x in g:
            if not x.ok and not (x.partial and x.order in merged):
                issues[x.code] = x.exclusion or ("整单未齐" if x.partial else "状态核对未通过")
            elif not (period[0] <= x.pushed <= period[1] if period else x.pushed.date() == now.date()):
                issues[x.code] = "超出推单日期"
            elif x.code in blocked:
                issues[x.code] = "已处理或条码锁定，请核对建批记录"
        if issues:
            explain(g, "同单其他条码暂缓 · " + next(iter(issues.values())))
            if notes is not None:
                notes.update(issues)
            skipped.append(key)
            continue
        explain((x for x in g if held_model(x, now)), "裁剪有图暂缓至 10:30")
        # 整单状态和条码先核对，型号只影响当前条码。
        g = [x for x in g if not held_model(x, now)]
        if not g:
            continue
        # 同排版按规则拆批：不同材质各入自己的池，绝不混进同一批；
        # 有明细没有对应规则时整单暂不拆，避免少建或漏料。
        parts = defaultdict(list)
        for x in g:
            n = next((n for n, r in enumerate(rules) if r.enabled and r.matches(x)), None)
            if n is None:
                explain(g, "同单有商品未匹配启用规则")
                skipped.append(key)
                break
            parts[n].append(x)
        else:
            for n, part in parts.items():
                keys = {batch_key(n, rules[n], x, separate) for x in part}
                if len(keys) != 1:
                    explain(part, "成品跨材质组，暂缓拆单")
                    skipped.append(key)
                    continue
                pools[keys.pop()].append(part)

    split_independent(pools, rules)

    def priority(g):
        due = min((x.deadline for x in g if x.deadline), default=datetime.max)
        return (
            due > now + timedelta(minutes=urgent),
            min(x.pushed for x in g),
            g[0].order,
        )

    batches = []
    waiting = []
    def pool_order(key):
        return (key[0], group_priority(key[1])) if isinstance(key, tuple) else (key, (0, ()))

    for pool in sorted(pools, key=pool_order):
        n = pool[0] if isinstance(pool, tuple) else pool
        r = rules[n]
        ordered = sorted(pools[pool], key=priority)
        if r.morning and r.reason in PRODUCTION_KINDS and set(r.materials.split(",")) == {"双面格", OIL}:
            ordered = morning_order(ordered, priority)
        if r.morning and r.reason == "单件":
            batches.extend((n, b) for b in morning_batches(ordered, r))
            continue
        remaining = limits.get(pool, limits.get(n)) if limits is not None else None
        chosen = []
        for g in ordered:
            if remaining is not None:
                if count(g) > remaining:
                    explain(g, "未入批 · 超出本轮选量或整单无法放入剩余额度")
                    waiting.extend(g)
                    continue
                remaining -= count(g)
            chosen.append(g)
        if (not r.exceed and r.reason in ("多件", MIXED_KIND)
                and any(x.reason == "多件" for g in chosen for x in g)
                and sum(count(g) for g in chosen) > r.target):
            batches.extend((n, batch) for batch in multi_batches(chosen, r.target))
            continue
        b = []
        for g in chosen:
            if (
                b
                and (not r.exceed or count(g) > r.target)
                and count(b) + count(g) > r.target
            ):
                if count(b) >= r.minimum or now.strftime("%H:%M") >= r.cutoff:
                    batches.append((n, b))
                else:
                    explain(b, f"未入批 · {count(b)} 张未满最低 {r.minimum} 张，{r.cutoff} 后可收尾")
                    waiting.extend(b)
                b = []
            b.extend(g)
            if count(b) >= r.target:
                batches.append((n, b))
                b = []
        if b:
            if now.strftime("%H:%M") >= r.cutoff or count(b) >= r.minimum:
                batches.append((n, b))
            else:
                explain(b, f"未入批 · {count(b)} 张未满最低 {r.minimum} 张，{r.cutoff} 后可收尾")
                waiting.extend(b)
    if not any(r.morning for r in rules):
        batches.sort(key=lambda pair: (all(priority([x])[0] for x in pair[1]), pair[0]))
    return batches, waiting, skipped


class Store:
    """历史清理约束：任何清理入口都只能删除 status <> '待核实' 的记录。
    待核实记录仍持有 reserved 条码锁，删掉会永久拦截这些条码且没有入口解除。"""

    # 待核实是真实提交的结果；模拟、演示由人工补录真实批次号，共用同一收尾流程。
    OPEN_STATUS = ("待核实", "模拟", "演示")
    HISTORY_DAYS = 7

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript(
            """create table if not exists settings(k text primary key,v text);
        create table if not exists history(id integer primary key,ts text, status text, batch text, details text);
        create index if not exists history_ts on history(ts);
        create table if not exists reserved(code text primary key,job integer);
        create table if not exists unfinished_parts(
            factory text, order_no text, code text, reason text, total integer,
            primary key(factory,order_no,code));
        create table if not exists daily_seen(
            day text, factory text, simulated integer, code text, order_no text,
            material text, reason text, seen_at text, note text,
            primary key(day,factory,simulated,code));
        create table if not exists daily_products(
            day text, factory text, code text, order_no text, product_code text,
            primary key(day,factory,code,order_no));
        create table if not exists erp_audited(
            day text, factory text, code text, order_no text, batch text, checked text,
            material text, reason text, primary key(day,factory,code));"""
        )

    def get(self, k, default):
        row = self.db.execute("select v from settings where k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, v):
        with self.db:
            self.db.execute(
                "insert or replace into settings values(?,?)",
                (k, json.dumps(v, ensure_ascii=False)),
            )

    def blocked(self):
        return {x[0] for x in self.db.execute("select code from reserved")}

    def pending(self):
        return self.db.execute(
            "select id from history where status='待核实'"
        ).fetchall()

    def prune_history(self, today):
        """按本机自然日清理建批明细。待核实和待解锁的解散批次保留原记录和锁。"""
        cutoff = (today - timedelta(days=self.HISTORY_DAYS - 1)).isoformat()
        expired = "ts < ? and status not in ('待核实','已创建后解散')"
        if not self.db.execute(f"select 1 from history where {expired} limit 1", (cutoff,)).fetchone():
            return 0
        with self.db:
            # history 的整数主键可能复用，旧锁不可随新批次解除。
            self.db.execute(
                f"update reserved set job=null where job in (select id from history where {expired})",
                (cutoff,))
            # 跨批订单的另一部分仍可能待生产，只保留整单核对需要的条码和件数。
            for (raw,) in self.db.execute(
                    "select details from history where ts < ? and status='已核实'", (cutoff,)):
                data = json.loads(raw)
                if data.get("factory"):
                    self.db.executemany(
                        "insert or replace into unfinished_parts values(?,?,?,?,?)",
                        ((data["factory"], x["order"], x["code"], x["reason"], x["order_total"])
                         for x in data["items"] if x["reason"] in ("成品", "多件")
                         and (x.get("order_total") or 0) > 1))
            self.db.execute("""delete from unfinished_parts where (factory,order_no) in (
                select factory,order_no from unfinished_parts group by factory,order_no
                having count(*) >= max(total))""")
            return self.db.execute(f"delete from history where {expired}", (cutoff,)).rowcount

    def verified_parts(self, factory):
        parts = {"成品": {}, "多件": {}}
        for order, code, reason, total in self.db.execute(
                "select order_no,code,reason,total from unfinished_parts where factory=?", (factory,)):
            parts[reason].setdefault(order, {})[code] = total
        for (details,) in self.db.execute("select details from history where status='已核实'"):
            data = json.loads(details)
            if not factory or data.get("factory") != factory:
                continue
            for x in data["items"]:
                if x["reason"] in parts and x.get("order_total"):
                    parts[x["reason"]].setdefault(x["order"], {})[x["code"]] = x["order_total"]
        return parts

    def record(self, r, b, status="待核实", factory=None):
        rule = asdict(r)
        rule["reason"] = hang_reason(rule["reason"])
        data = json.dumps(
            dict(
                factory=factory,
                rule=rule,
                layout=r.layout,
                total=count(b),
                materials=material_summary(b),
                items=list(map(asdict, b)),
            ),
            ensure_ascii=False,
            default=str,
        )
        with self.db:
            job = self.db.execute(
                "insert into history(ts,status,batch,details) values(?,?,?,?)",
                (str(datetime.now())[:19], status, "", data),
            ).lastrowid
            if status == "待核实":
                self.db.executemany(
                    "insert into reserved values(?,?)", [(i.code, job) for i in b]
                )
        return job

    def finish(self, job, no, source=""):
        with self.db:
            changed = self.db.execute(
                "update history set status=?,batch=? where id=? and status in (?,?,?)",
                ("已核实" if no else "已确认未创建", no, job, *self.OPEN_STATUS),
            )
            if no and source and changed.rowcount:
                raw, = self.db.execute("select details from history where id=?", (job,)).fetchone()
                updated = dict(json.loads(raw), verified_by=source,
                               verified_at=datetime.now().isoformat(" ", timespec="microseconds"))
                self.db.execute("update history set details=? where id=?",
                                (json.dumps(updated, ensure_ascii=False), job))
            if not no and changed.rowcount:
                self.db.execute("delete from reserved where job=?", (job,))

    def review_candidates(self):
        snapshot = self.get("latest_batch_list", {})
        numbers = {r["no"] for r in snapshot.get("rows", [])}
        started = snapshot.get("started") or ""
        result = {}
        for job, ts, status, no, raw in self.db.execute(
                "select id,ts,status,batch,details from history where status in ('待核实','已创建后解散','已核实')"):
            if status != "已核实":
                result[job] = status
            elif no and ts[:10] == snapshot.get("day") and no not in numbers:
                data = json.loads(raw)
                if (data.get("factory") and data["factory"] == snapshot.get("factory")
                        and data.get("verified_at", ts) < started):
                    result[job] = "列表未见，待查"
        return result

    def release_dissolved(self, record, codes):
        job, ts, status, number, raw, _ = record
        data = json.loads(raw)
        expected = [x["code"] for x in data["items"]]
        if (status not in ("已核实", "已创建后解散") or not codes or len(expected) != len(codes)
                or set(expected) != codes or not data.get("factory")):
            raise ValueError("解散记录与核验条码不一致")
        data["released_at"] = datetime.now().isoformat(" ", timespec="seconds")
        data["released_from"] = status
        with self.db:
            changed = self.db.execute(
                """update history set status='已解散并解锁',details=?
                   where id=? and ts=? and status=? and batch is ? and details=?""",
                (json.dumps(data, ensure_ascii=False), job, ts, status, number, raw))
            locked = {c for c, in self.db.execute("select code from reserved where job=?", (job,))}
            if changed.rowcount != 1 or locked != codes:
                raise ValueError("记录或条码锁已变化，未解除锁定")
            self.db.execute("delete from reserved where job=?", (job,))
            for x in data["items"]:
                args = (ts[:10], data["factory"], x["code"], x["order"])
                self.db.execute("delete from erp_audited where day=? and factory=? and code=? and order_no=? and batch=?",
                                (*args, number))
                self.db.execute("""update daily_seen set note='未入批 · 原批次已解散，请重新查询'
                                   where day=? and factory=? and code=? and order_no=? and simulated=0""", args)

    def remember_query(self, now, factory, simulated, items, merged=(), held=(), notes=None):
        items = list(items)
        def note(x):
            if notes and x.code in notes:
                return notes[x.code]
            if x.order in held:
                return "本轮跳过或关联暂缓"
            if not x.ok and not (x.partial and x.order in merged):
                return x.exclusion or "状态或整单核对未通过"
            if held_model(x, now):
                return "型号暂缓"
            return ""
        with self.db:
            self.db.executemany(
                """insert into daily_products(day,factory,code,order_no,product_code) values(?,?,?,?,?)
                   on conflict(day,factory,code,order_no) do update set
                   product_code=excluded.product_code""",
                ((str(now.date()), factory or "", x.code, x.order, x.product_code)
                 for x in items if x.code and x.product_code))
            self.db.executemany(
                "insert or replace into daily_seen values(?,?,?,?,?,?,?,?,?)",
                ((str(now.date()), factory or "", int(simulated), x.code, x.order,
                  x.material, x.reason, now.strftime("%H:%M:%S"), note(x))
                 for x in items if x.code)
            )

    def sync_audited(self, now, factory, rows):
        """仅给本机同厂同订单同条码补充接口证据，不解锁待核实批次。"""
        if not factory:
            raise ValueError("缺少工厂编号")
        day = str(now.date())
        seen = {}
        for code, order, material, reason in self.db.execute(
                "select code,order_no,material,reason from daily_seen where day=? and factory=?",
                (day, factory)):
            seen[code, order] = material, reason
        for _, _, status, _, raw, _ in self.history(day, limit=-1):
            record = json.loads(raw)
            if record.get("factory") != factory or status == "演示":
                continue
            for x in record["items"]:
                seen[x["code"], x["order"]] = x.get("material", ""), x.get("reason", "")
        matches = []
        for code, (trade, _, info, _) in rows.items():
            order = str(trade.get("tid") or "")
            no = str(info.get("batchNo") or "").strip()
            if no and (code, order) in seen:
                matches.append((day, factory, code, order, no, now.strftime("%H:%M:%S"), *seen[code, order]))
        with self.db:
            self.db.execute("delete from erp_audited where day=? and factory=?", (day, factory))
            self.db.executemany("insert into erp_audited values(?,?,?,?,?,?,?,?)", matches)
        return len(matches)

    def batch_overview(self, day, factory=None):
        snapshot = self.get("latest_batch_list", {})
        if snapshot.get("day") != day or (factory and snapshot.get("factory") != factory):
            snapshot = None
        if snapshot:
            factory = snapshot["factory"]
        # 旧版快照只记录同步结束时间，旧建批记录只记录提交时间。
        started = (snapshot.get("started") or f"{day} {snapshot['checked']}") if snapshot else None
        rows = {}
        local = {}
        for _, ts, status, no, raw, _ in self.history(day, limit=-1):
            if status != "已核实" or not no:
                continue
            record = json.loads(raw)
            if not record.get("factory") or record.get("verified_by") != "程序建批":
                continue
            factory = factory or record["factory"]
            if record["factory"] != factory or no in local:
                continue
            items = record.get("items", [])
            kinds = {x.get("kind") or x.get("reason") for x in items}
            local[no] = (ts[11:19], "本机自动建批", no, None, record.get("layout", ""),
                         material_summary(items), "、".join(k for k in PRODUCTION_KINDS if k in kinds))
            # 查询开始后才核实的批次可能尚未出现在本次 ERP 结果中。
            if not started or record.get("verified_at", ts) >= started:
                rows[no] = local[no]
        def kind_label(value):
            labels = {"单": "单件", "多": "多件"}
            return "、".join(labels.get(k, k) for k in (value or "").split("、"))
        for x in (snapshot or {}).get("rows", []):
            no = x["no"]
            previous = local.get(no)
            rows[no] = (x["time"], "本机自动建批" if previous else "其他来源", no, (x["mapped"], x["total"]) if "mapped" in x else None,
                        x.get("scheme") or (previous[4] if previous else ""),
                        x.get("category") or (previous[5] if previous else ""),
                        kind_label(x.get("kind")) or (previous[6] if previous else ""))
        return snapshot, sorted(rows.values(), key=lambda row: (row[0], row[2]), reverse=True)

    def overview(self, day, simulated):
        """按本机记录日、工厂和条码归并。历史核实结果优先于重复查询。"""
        data, sources = {}, {}
        products = {(f, c, o): p for f, c, o, p in self.db.execute(
            "select factory,code,order_no,product_code from daily_products where day=?", (day,))}
        for factory, code, order, material, reason, time, note in self.db.execute(
                "select factory,code,order_no,material,reason,seen_at,note from daily_seen "
                "where day=? and simulated=?", (day, int(simulated))):
            data[factory, code] = (time, "异常或暂缓" if note and not note.startswith("未入批 · ") else "未入批",
                                   order, code, material, reason, factory, (note or "尚无本日完成记录").removeprefix("未入批 · "))
        # 不受建批记录页 500 行显示上限影响；不计演示与已确认未创建。
        for _, ts, status, no, raw, _ in self.history(day, limit=-1):
            if status not in (("模拟",) if simulated else ("已核实", "待核实")):
                continue
            record = json.loads(raw)
            factory = record.get("factory") or ""
            for x in record["items"]:
                key = factory, x["code"]
                if key in data and (data[key][1] == "待核实" or (status != "待核实" and data[key][1] in ("已模拟", "已核实"))):
                    continue
                sources[key] = record.get("verified_by", "")
                identity = factory, x["code"], x["order"]
                products[identity] = x.get("product_code") or products.get(identity, "")
                data[key] = (ts[11:19], "已模拟" if simulated else status,
                             x["order"], x["code"], x.get("material", ""), x.get("reason", ""),
                             factory, no or ("请到建批记录核实" if status == "待核实" else "模拟未提交"))
        if not simulated:
            for factory, code, order, no, checked, material, reason in self.db.execute(
                    "select factory,code,order_no,batch,checked,material,reason from erp_audited where day=?", (day,)):
                key = factory, code
                previous = data.get(key)
                if previous and previous[1] == "待核实":
                    continue
                if previous and (previous[2] != order or (previous[1] == "已核实" and previous[7] != no)):
                    data[key] = (*previous[:1], "异常或暂缓", *previous[2:7], "ERP 与本机记录不一致，请人工核对")
                elif not previous or previous[1] != "已核实":
                    data[key] = (checked, "ERP 已建批", order, code, material, reason, factory, no)
        for key, source in sources.items():
            entry = data[key]
            if source and entry[1] == "已核实":
                data[key] = (*entry[:7], f"{entry[7]} · {source}")
        return [(*r, products.get((r[6], r[3], r[2]), ""))
                for r in sorted(data.values(), reverse=True)]

    def history_days(self):
        return self.db.execute(
            "select substr(ts,1,10) as day,count(*) from history group by day order by day desc"
        ).fetchall()

    def history(self, day=None, limit=500):
        where, args = ("where substr(ts,1,10)=?", (day,)) if day else ("", ())
        return self.db.execute(
            "select id,ts,status,batch,details,"
            "row_number() over (partition by substr(ts,1,10) order by id) as seq "
            f"from history {where} order by id desc limit {limit}",
            args,
        ).fetchall()


def demo(now):
    return [
        Item(
            f"例单{i}",
            f"DEMO{i}",
            "单件",
            "双面格",
            "标准",
            q,
            now.replace(hour=0, minute=i, second=0),
            now + timedelta(minutes=15) if i == 2 else None,
            i != 5,
        )
        for i, q in enumerate([48, 50, 5, 95, 17, 9])
    ]


NODE_DEFAULTS = [
    ["", "吸水皮革", "单件和多件"],
    ["", "双面格,防辣椒油", "单件和多件"],
    ["", ",".join(MIXED_MATERIALS), "单件和多件"],
    ["", "浴室吸水植绒", "单件和多件"],
    ["", "浴室吸水科技布", "单件和多件"],
    ["", "", "成品"],
]


def node_schedule(entries):
    import re
    result = defaultdict(list)
    seen = set()
    for times, materials, kind in entries:
        if not times.strip():
            continue
        names = [m.strip() for m in materials.replace("，", ",").split(",") if m.strip()]
        if kind == "成品":
            names = []
        elif not names or (len(names) > 1 and any(m.startswith("浴室吸水") for m in names)):
            raise ValueError("生产需填材质，浴室吸水材质需单独一行")
        for point in times.replace("，", ",").split(","):
            point = point.strip()
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", point):
                raise ValueError("时间请使用 09:30,13:20 格式")
            for reason in (["单件", "多件"] if kind == "单件和多件" else [kind]):
                for name in names or ["成品"]:
                    key = (point, reason, name)
                    if key in seen:
                        raise ValueError(f"{point} 重复配置 {name} {reason}")
                    seen.add(key)
                result[point].append(Rule(reason=reason, materials=",".join(names),
                                          colors="", minimum=1, node=True))
    return {point: production_rules(rules) for point, rules in result.items()}
