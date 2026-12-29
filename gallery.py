"""早班生产标准单件按完整商品编码核图。"""
import os
from dataclasses import replace


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".psd", ".psb", ".bmp", ".webp"}
PREFIX = "早班核图 · "


def check_gallery(results, root, log, check):
    if not root:
        return
    candidates = {x.code: x for found in results.values() for x in found
                  if x.reason == "单件" and x.color == "标准" and (x.ok or x.partial)}
    if not candidates:
        return
    names = {code: x.product_code.strip().lower() for code, x in candidates.items()}
    pending = set(names.values()) - {"", "-", "—"}
    matched = set()
    folders = [root]
    errors = 0
    log(f"早班核图 · {len(candidates)} 个条码，{len(pending)} 个图名 · {root}")
    while folders and pending:
        check()
        folder = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for i, entry in enumerate(entries):
                    if i % 256 == 0:
                        check()
                    if entry.is_dir(follow_symlinks=False):
                        if not entry.is_junction():
                            folders.append(entry.path)
                        continue
                    stem, ext = os.path.splitext(entry.name.lower())
                    if stem in pending and ext in IMAGE_SUFFIXES and entry.is_file():
                        matched.add(stem)
                        pending.remove(stem)
                        if not pending:
                            break
        except InterruptedError:
            raise
        except OSError as exc:
            errors += 1
            log(f"图库读取失败 · {folder} · {exc}")
    holds = {}
    for code, name in names.items():
        if name in matched:
            continue
        x = candidates[code]
        if name in ("", "-", "—"):
            reason = "商品编码缺失"
        elif errors:
            reason = "图库读取不完整，无法确认 · " + x.product_code
        else:
            reason = "图库缺图 · " + x.product_code
        holds[code] = PREFIX + reason
        log(f"订单 {x.order} · 条码 {code} · {holds[code]}")
    for index, found in results.items():
        results[index] = [replace(x, ok=False, partial=False, exclusion=holds[x.code])
                          if x.code in holds else x for x in found]
    log(f"早班核图 · 匹配 {len(names) - len(holds)} 张，暂缓 {len(holds)} 张")
