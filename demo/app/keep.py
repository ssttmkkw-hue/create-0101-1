"""免费档没有持久磁盘，一休眠数据就没了。所以让平板替服务器保管一份：

每次对表，服务器把提醒和收听进度交给平板存着；服务器清空后第一次对表时，平板交回来，服务器恢复。
"""
import logging

from . import extras, resources

log = logging.getLogger("keep")
# 启动时两个文件都没有 = 数据被清空过（或第一次用），等平板交回来
_waiting = not extras.REMIND.exists() and not resources.STATE_FILE.exists()


def snapshot() -> dict:
    return {"reminders": extras.reminders(), "state": resources.load_state()}


def restore(keep) -> bool:
    """只在清空后的第一次对表时恢复；之后以服务器为准，否则删掉的提醒会复活。"""
    global _waiting
    if not _waiting or not isinstance(keep, dict):
        return False
    ks = keep.get("state")
    ks = ks if isinstance(ks, dict) else {}
    if not (keep.get("reminders") or ks.get("works") or ks.get("last")):
        return False      # 这台设备没存着东西（比如新装的手机），继续等有数据的那台
    _waiting = False
    rs = extras.reminders()
    have = {r["id"] for r in rs}
    old = [r for r in (keep.get("reminders") or []) if isinstance(r, dict) and r.get("id") and r["id"] not in have
           and isinstance(r.get("next"), (int, float)) and r.get("time") and r.get("text")]
    for r in old:
        r["daily"] = bool(r.get("daily"))
    extras._save_reminders(old + rs)

    st = resources.load_state()
    for wid, p in (ks.get("works") or {}).items():
        if isinstance(p, dict) and p.get("episode") and p.get("at", 0) > st["works"].get(wid, {}).get("at", 0):
            st["works"][wid] = p
    kl = ks.get("last")
    if isinstance(kl, dict) and kl.get("at", 0) > (st.get("last") or {}).get("at", 0):
        st["last"] = kl
    resources.save_state(st)
    log.info("从平板恢复：提醒 %d 条，进度 %d 部", len(old), len(ks.get("works") or {}))
    return bool(old or ks.get("works") or kl)
