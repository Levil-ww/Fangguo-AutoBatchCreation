from dataclasses import dataclass, asdict, replace
from datetime import datetime, timedelta
from collections import defaultdict
import sqlite3, json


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

    @property
    def label(self):
        if (self.morning or self.node) and self.reason == "成品":
            return f"成品 · {self.finished_kind or '不限单多'} · 不限材质和颜色"
        return " · ".join((self.reason, self.materials, self.colors or "不限颜色"))

    @property
    def layout(self):
        return "货架成品" if self.reason == "成品" else "生产"

    def for_items(self, items):
        if self.reason == "成品" or not items:
            return self
        present = {x.material for x in items}
        names = [m for m in self.materials.split(",") if m in present]
        return replace(self, materials=",".join(names)) if names else self

    def matches(self, x):
        if (self.morning or self.node) and self.reason == "成品":
            return x.reason == "成品" and (not self.finished_kind or x.kind == self.finished_kind)
        return (
            x.reason == self.reason
            and x.material in self.materials.split(",")
            and (self.node or x.color in self.colors.split(","))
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
    return (now.hour, now.minute) < (10, 30) and (
        not x.model.strip(" -") or "裁剪有图" in x.model
    )


def followup_rules(rules):
    """Resolve overlaps in the configured order before querying the ERP."""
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
                                  materials="" if finished else ",".join(fresh),
                                  minimum=1 if finished else r.minimum))
    return result


def shift_action(now):
    return "morning" if (now.hour, now.minute) < (8, 20) else "run"


def morning_rules():
    return [
        Rule(materials=material, minimum=1, morning=True)
        for material in ("吸水皮革", "双面格,防辣椒油")
    ] + [Rule(reason="成品", materials="", colors="", minimum=1, morning=True, finished_kind=k)
         for k in ("单件", "多件")]


def morning_batches(groups, rule):
    if rule.reason == "单件":
        if any(count(g) != 1 for g in groups):
            raise ValueError("标准单件含多张，请检查单多类型")
        n = len(groups)
        parts = min(n, max(2, (n + rule.target - 1) // rule.target))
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


def plan(items, rules, now, urgent=60, blocked=(), period=None, limits=None, merged=()):
    groups = defaultdict(list)
    seen = {}
    for x in items:
        if not x.code or not x.order or x.qty <= 0:
            raise ValueError("订单号、条码或张数异常")
        if x.code in seen:
            if seen[x.code] != x:
                raise ValueError("条码信息冲突，请刷新")
            continue
        seen[x.code] = x
        groups[(x.order, x.reason == "成品")].append(x)
    pools = defaultdict(list)
    skipped = []
    for (key, _), g in groups.items():
        if any(
            (not x.ok and not (x.partial and x.order in merged))
            or held_model(x, now)
            or (
                not period[0] <= x.pushed <= period[1]
                if period
                else x.pushed.date() != now.date()
            )
            or x.code in blocked
            for x in g
        ):
            skipped.append(key)
            continue
        for n, r in enumerate(rules):
            if r.enabled and all(r.matches(x) for x in g):
                pools[n].append(g)
                break
        else:
            skipped.append(key)

    def priority(g):
        due = min((x.deadline for x in g if x.deadline), default=datetime.max)
        return (
            due > now + timedelta(minutes=urgent),
            min(x.pushed for x in g),
            g[0].order,
        )

    batches = []
    waiting = []
    for n, r in enumerate(rules):
        if r.morning and r.reason == "单件":
            batches.extend((n, b) for b in morning_batches(sorted(pools[n], key=priority), r))
            continue
        b = []
        remaining = limits.get(n) if limits is not None else None
        for g in sorted(pools[n], key=priority):
            if remaining is not None:
                if count(g) > remaining:
                    waiting.extend(g)
                    continue
                remaining -= count(g)
            if (
                b
                and (not r.exceed or count(g) > r.target)
                and count(b) + count(g) > r.target
            ):
                if count(b) >= r.minimum or now.strftime("%H:%M") >= r.cutoff:
                    batches.append((n, b))
                else:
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
                waiting.extend(b)
    if not any(r.morning for r in rules):
        batches.sort(key=lambda pair: (all(priority([x])[0] for x in pair[1]), pair[0]))
    return batches, waiting, skipped


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript(
            """create table if not exists settings(k text primary key,v text);
        create table if not exists history(id integer primary key,ts text, status text, batch text, details text);
        create table if not exists reserved(code text primary key,job integer);"""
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

    def verified_parts(self, factory):
        parts = {"成品": {}, "多件": {}}
        for (details,) in self.db.execute("select details from history where status='已核实'"):
            data = json.loads(details)
            if not factory or data.get("factory") != factory:
                continue
            for x in data["items"]:
                if x["reason"] in parts and x.get("order_total"):
                    parts[x["reason"]].setdefault(x["order"], {})[x["code"]] = x["order_total"]
        return parts

    def record(self, r, b, status="待核实", factory=None):
        data = json.dumps(
            dict(
                factory=factory,
                rule=asdict(r),
                layout=r.layout,
                total=count(b),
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

    def finish(self, job, no):
        with self.db:
            self.db.execute(
                "update history set status=?,batch=? where id=? and status='待核实'",
                ("已核实" if no else "已确认未创建", no, job),
            )
            if not no:
                self.db.execute("delete from reserved where job=?", (job,))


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
    ["", "pu防水", "单件和多件"],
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
    return dict(result)
