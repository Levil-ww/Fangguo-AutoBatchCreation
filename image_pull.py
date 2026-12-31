"""方果拉图 2.0 adapter. Only address controls within one verified WinForms window."""
import ctypes as c
from pathlib import Path
import re
import uuid


def pull_label(scheme, progress, row):
    if row.get("printed") or row.get("previously_printed"):
        return "已印刷，跳过"
    if not progress or not scheme:
        return "待同步"
    if not re.fullmatch(r"(?:UV[:：])?生产", scheme.replace(" ", "")):
        return "不参与"
    if row.get("printed") is None:
        return "待同步印刷"
    done, total = progress
    return "可拉图" if done == total and total > 0 else "待套图"


def eligible(rows):
    ready = [r for r in rows
             if pull_label(r.get("scheme"), (r.get("mapped"), r.get("total", 0)), r) == "可拉图"]
    return sorted(ready, key=lambda r: (r["time"], r["no"]))


def remember_printed(store, day, data):
    # Preserve the ERP count separately from the permanent skip decision.
    key = f"printed:{day}:{data['factory']}"
    history = set(store.get(key, []))
    before = len(history)
    for row in data["rows"]:
        no = row["no"]
        if row.get("printed"):
            history.add(no)
        elif no in history:
            row["previously_printed"] = True
    if len(history) != before:
        store.put(key, sorted(history))


def images(root, no):
    folders = [p for p in Path(root).iterdir() if p.is_dir() and
               re.fullmatch(re.escape(no) + r"(?:[（(].*[）)])?", p.name)]
    if len(folders) > 1:
        raise ValueError("同批次存在多个目录")
    if not folders:
        return None
    files = [p for p in folders[0].iterdir() if p.suffix.lower() in
             {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"} and p.is_file()]
    return sum(p.stat().st_size > 0 for p in files)


def completed(log, no, total):
    # Only inspect text appended since submission. Some versions omit the
    # batch number on the completion line, but report it at scan time.
    starts = re.findall(r"批次号\s*[:：]\s*([0-9A-Za-z]+)", log)
    directories = re.findall(r"批次号目录[^\r\n]*[\\/]([0-9]+)(?=[(（]|\s|$)", log)
    if any(value != no for value in starts + directories):
        return False
    lines = [line for line in log.splitlines() if "拉图完成" in line]
    if len(lines) != 1:
        return False
    line = lines[0]
    nums = re.search(r"预计拉取图片\D*(\d+)\D*空白图\D*(\d+)[】\]]?\s*(\S*)\s*$", line)
    if not nums:
        return False
    suffix = nums[3]
    if suffix:
        if suffix != no:
            return False
    elif starts != [no] or log.index("批次号") > log.index("拉图完成"):
        return False
    if (int(nums[1]), int(nums[2])) != (total, 0):
        raise ValueError("拉图完成记录数量不符或含空白图")
    return True


def checked(hwnd):
    # WinForms owner-drawn buttons always return zero for BM_GETCHECK.
    import pythoncom
    ptr = c.c_void_p()
    iid = uuid.UUID("618736e0-3c3d-11cf-810c-00aa00389b71").bytes_le
    c.oledll.oleacc.AccessibleObjectFromWindow(hwnd, -4, iid, c.byref(ptr))
    try:
        obj = pythoncom.ObjectFromAddress(ptr.value, pythoncom.IID_IDispatch)
        return bool(obj.Invoke(-5007, 0, 2, True, 0) & 16)
    finally:
        release = c.cast(ptr, c.POINTER(c.POINTER(c.c_void_p)))[0][2]
        c.WINFUNCTYPE(c.c_ulong, c.c_void_p)(release)(ptr)


def message(hwnd, msg, size=0, param=0):
    result = c.c_size_t()
    if not c.windll.user32.SendMessageTimeoutW(hwnd, msg, size, param, 2, 1500, c.byref(result)):
        raise ValueError("拉图工具未响应")
    return result.value


def read(hwnd):
    size = message(hwnd, 14) + 2
    buf = c.create_unicode_buffer(size)
    message(hwnd, 13, size, buf)
    return buf.value


class Tool:
    def __init__(self):
        import win32gui as w
        windows = []
        def collect(h, _):
            if w.IsWindowVisible(h) and w.GetWindowText(h).startswith("方果ERP 拉图工具2.0"):
                windows.append(h)
        w.EnumWindows(collect, None)
        if len(windows) != 1 or not w.IsWindowEnabled(windows[0]):
            raise ValueError("请打开唯一的方果ERP 拉图工具2.0，并处理弹窗")
        self.window = windows[0]
        self.title = w.GetWindowText(self.window)
        children = []
        w.EnumChildWindows(self.window, lambda h,_: children.append(h), None)
        def control(kind, label=None):
            matches = [h for h in children if w.GetClassName(h).startswith("WindowsForms10."+kind+".")
                       and (label is None or w.GetWindowText(h).rstrip(":：") == label)]
            if len(matches) != 1:
                raise ValueError("无法唯一定位拉图控件 " + (label or kind))
            return matches[0]
        def adjacent(label):
            caption = control("STATIC", label)
            _, y, right, bottom = w.GetWindowRect(caption)
            edits = []
            for h in children:
                if w.GetClassName(h).startswith("WindowsForms10.EDIT.") and w.GetParent(h)==w.GetParent(caption):
                    x, top, _, end = w.GetWindowRect(h)
                    if x >= right and top <= (y+bottom)//2 <= end:
                        edits.append((x,h))
            if not edits:
                raise ValueError("找不到"+label+"输入框")
            return min(edits)[1]
        for name, expected in (("批次",True),("批次号",True),("自动拉图",True),
                               ("多批同文件夹",False),("连续拉图",False),("裁片拉图",False)):
            if checked(control("BUTTON", name)) != expected:
                raise ValueError(("请勾选" if expected else "请取消勾选")+name)
        self.scan = adjacent("扫码")
        self.root = read(adjacent("保存主路径")).strip()
        if not Path(self.root).is_absolute() or not Path(self.root).is_dir():
            raise ValueError("请检查拉图保存主路径")
        self.log = read(control("RICHEDIT50W"))
        if not w.IsWindowEnabled(self.scan):
            raise ValueError("扫码框不可用")

    def send(self, no):
        import win32gui as w
        if not re.fullmatch("[0-9]+", no):
            raise ValueError("批次号不是纯数字，请核对")
        if not message(self.scan, 12, 0, c.c_wchar_p(no)) or read(self.scan) != no:
            raise ValueError("扫码回填失败")
        w.PostMessage(self.scan, 0x100, 13, 0x1c0001)
        w.PostMessage(self.scan, 0x101, 13, 0xc01c0001)

def inspect_tool(active=None, target=None, no=None):
    import pythoncom
    pythoncom.CoInitialize()
    try:
        tool = Tool()
        identity = [tool.window, tool.title, tool.root]
        if target and target != identity:
            raise ValueError("拉图窗口、账号或保存主路径已变化")
        if active:
            count = images(tool.root, active["no"])
            log = tool.log[active["offset"]:]
            ok = completed(log, active["no"], active["total"])
            if ok and count != active["total"]:
                raise ValueError(f"完成日志与目录不符，实有 {count or 0} 张")
            return count or 0, ok
        if no:
            count = images(tool.root, no)
            if count is not None:
                return count, None
            if re.search(r"拉图完成[^\r\n]*?(?<!\d)" + re.escape(no) + r"\s*$", tool.log, re.M):
                raise ValueError("已有完成日志但未找到目录")
            return None, len(tool.log)
        return identity
    finally:
        pythoncom.CoUninitialize()


def submit(target, no, offset):
    import pythoncom
    pythoncom.CoInitialize()
    try:
        tool = Tool()
        if ([tool.window,tool.title,tool.root] != target or len(tool.log) != offset
                or images(tool.root,no) is not None):
            raise ValueError("拉图工具状态已变化，未提交")
        tool.send(no)
    finally:
        pythoncom.CoUninitialize()
