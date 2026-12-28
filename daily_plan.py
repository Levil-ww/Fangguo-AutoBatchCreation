from datetime import timedelta
from uuid import uuid4
from engine import morning_rules, node_schedule, shift_groups

GROUPS = ["早班规则", "常规规则", "PU 组", "常规＋PU", "仅成品", "自定义"]
KINDS = ["指定时间", "满量执行", "满量或到点", "时段内一次"]


def task(name, start, group, kind=0, end=None, minimum=30, uid=None):
    return dict(id=uid or uuid4().hex, name=name, start=start, end=end or start,
                group=group, kind=kind, minimum=minimum, interval=1, enabled=True,
                carry=False, custom=[])


def defaults(minimum=30):
    return [
        task("早班建批", "00:00", 0, 3, "08:30", minimum, "morning"),
        task("PU 建批", "09:00", 2, uid="pu"),
        task("上午建批", "10:30", 1, uid="am"),
        task("午前建批", "11:30", 1, uid="noon"),
        task("午后建批", "13:00", 3, uid="pm"),
        task("下午建批", "15:00", 1, uid="afternoon"),
        task("尾班建批", "16:00", 3, 3, "16:10", uid="last"),
    ]


def resolve(t, rules, morning=None):
    group = t["group"]
    if group == 0:
        return morning_rules() if morning is None else [r for r in morning if r.enabled]
    if group == 5:
        return node_schedule([("12:00", m, k) for m, k in t["custom"]]).get("12:00", [])
    normal, mixed = shift_groups(rules)
    if group == 4:
        return [r for r in normal if r.reason == "成品"]
    return {1: normal, 2: mixed, 3: normal + mixed}[group]


def exclusive_end(t):
    # The morning cutoff is exclusive. The last 16:10 minute remains usable.
    return t["kind"] == 1 or (t["kind"] == 3 and t["group"] == 0)


def timing(t):
    return t["start"] if not t["kind"] else t["start"] + "–" + t["end"]


def condition(t):
    if t["kind"] in (1, 2):
        tail = "到点执行" if t["kind"] == 2 else ("顺延" if t["carry"] else "到点跳过")
        return f'满 {t["minimum"]} 单 · {tail}'
    return "到点执行" if not t["kind"] else "时段内一次"


class DailyPlan:
    def __init__(self, store, tasks, boot):
        self.store, self.boot = store, boot
        self.tasks = sorted((t for t in tasks if t["enabled"]), key=lambda t: t["start"])
        self.authorized_day = None
        self.day = None
        self.queue = []

    def refresh(self, now):
        if self.day == now.date():
            return
        self.day = now.date()
        mode, _, factory = self.boot
        self.key = f'plan/{factory}/{int(bool(mode))}/{self.day}'
        self.records = self.store.get(self.key, {})
        self.retry = {}
        self.queue.clear()
        self.same_minute = set()

    def save(self, t, status, now):
        self.records[t["id"]] = now.strftime("%H:%M") + " " + status
        self.store.put(self.key, self.records)

    def status(self, t, now):
        if self.day is None:
            self.refresh(now)
        if not t["enabled"]:
            return "已停用"
        if t["id"] in self.records:
            return self.records[t["id"]]
        if t in self.queue:
            return "已排队"
        if t["id"] in self.retry and now.strftime("%H:%M") < t["end"]:
            return "等待复查 " + self.retry[t["id"]].strftime("%H:%M")
        hm = now.strftime("%H:%M")
        if hm > t["end"] or (hm == t["end"] and exclusive_end(t)):
            return "待顺延" if t["carry"] else "已过时段"
        return "等待执行" if hm < t["start"] else "已到时间"

    def collect(self, now):
        self.refresh(now)
        hm = now.strftime("%H:%M")
        # Queue simultaneous tasks before the first starts.
        for t in self.tasks:
            uid = t["id"]
            if uid in self.records or t in self.queue or hm < t["start"]:
                continue
            if t["kind"] == 1 and hm >= t["end"]:
                if t["carry"]:
                    target = next((x for x in self.tasks if x["start"] >= t["end"]), None)
                    if target and hm < target["start"]:
                        continue
                    if target and hm == target["start"]:
                        self.queue.append(t)
                        continue
                self.save(t, "已跳过", now)
            elif hm > t["end"] or (exclusive_end(t) and hm == t["end"]):
                self.save(t, "已跳过", now)
            elif hm == t["end"] or now >= self.retry.get(uid, now):
                self.queue.append(t)

    def take(self, now):
        self.collect(now)
        hm = now.strftime("%H:%M")
        while self.queue:
            t = self.queue.pop(0)
            if t["id"] in self.records:
                continue
            # 排队期间可能一直在等上一批确认，取出时再检查能否启动。
            if t["kind"] == 1 and hm >= t["end"] and t["carry"]:
                target = next((x["start"] for x in self.tasks if x["start"] >= t["end"]), None)
                if target and hm < target:
                    continue
                if target == hm:
                    return t
            if hm > t["end"] or (hm == t["end"] and exclusive_end(t)):
                if t["kind"] != 0 or t["id"] not in self.same_minute:
                    self.save(t, "已跳过", now)
                    continue
            return t

    def claim(self, t, now, manual=False):
        self.refresh(now)
        if t["id"] in self.records and not (manual and self.records[t["id"]].endswith("已跳过")):
            return False
        if not manual:
            # 同一分钟已触发的定点任务依次执行。明确规定窗口的任务不能延长。
            hm = now.strftime("%H:%M")
            self.same_minute.update(x["id"] for x in self.queue if x["kind"] == 0 and x["start"] == hm)
        self.save(t, "执行中或中断，请核实", now)
        return True

    def finish(self, t, now, success, waiting=False, expired=False, detail=""):
        if waiting and success and now.date() == self.day:
            self.records.pop(t["id"], None)
            self.store.put(self.key, self.records)
            self.retry[t["id"]] = now + timedelta(minutes=t["interval"])
        else:
            result = "已完成" if success else "已中止，请核实"
            self.save(t, ("已截止" if expired else result) + detail, now)
