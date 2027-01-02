"""叫名字：判断一句话是不是在叫收音机，并取出名字后面的话。识别常把名字听成同音字，一起认。"""
import re

NAMES = {          # 名字 → (读音相近的写法, 后面跟着这些字就不是在叫它)
    "小白": ("[小晓笑肖萧][白百柏拜摆佰]", "菜|兔|鼠|狗|鞋"),
    "小美": ("[小晓笑肖萧][美每镁]", ""),
    "小宝": ("[小晓笑肖萧][宝保饱堡]", ""),
    "小明": ("[小晓笑肖萧][明名鸣铭]", ""),
    "小雨": ("[小晓笑肖萧][雨语宇羽]", ""),
    "老朋友": ("老朋友", "们"),
    "小福": ("[小晓笑肖萧][福伏扶服浮芙]", ""),          # 这两个不再给选，老页面可能还在用
    "小安": ("[小晓笑肖萧][安鞍庵]", ""),
}
_GAP = r"[\s，。！？、,.!?~…]*"


def match(text: str, name: str):
    """没叫名字返回 None；叫了返回名字后面的话（可能是空的）。名字要在开头附近，免得聊天里提到也算。
    name 可以是几个名字，用逗号隔开。"""
    if "," in name:
        return next((r for r in (match(text, n) for n in name.split(",")) if r is not None), None)
    name = re.sub(r"^(.+)\1$", r"\1", name)          # "小宝小宝" 按 "小宝" 认
    sound, no = NAMES.get(name) or NAMES["小白"]
    one = sound + (f"(?!{no})" if no else "")
    m = re.match(rf"^.{{0,6}}?{one}(?:{_GAP}(?:{one}|同学))*", text.strip())
    if not m:
        return None
    rest = text.strip()[m.end():]
    return re.sub(rf"^(?:{_GAP}(?:你好|您好|在吗|在不在|[啊呀哎诶呢]))*{_GAP}", "", rest).strip()
