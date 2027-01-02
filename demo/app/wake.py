"""叫名字：判断一句话是不是在叫收音机，并取出名字后面的话。识别常把名字听成同音字，一起认。"""
import re

NAMES = {          # 名字 → (读音相近的写法, 后面跟着这些字就不是在叫它)
    "小白": ("[小晓笑肖萧][白百柏拜摆佰]", "菜|兔|鼠|狗|鞋"),
    "小福": ("[小晓笑肖萧][福伏扶服浮芙]", ""),
    "小安": ("[小晓笑肖萧][安鞍庵]", ""),
}
_GAP = r"[\s，。！？、,.!?~…]*"


def match(text: str, name: str):
    """没叫名字返回 None；叫了返回名字后面的话（可能是空的）。名字要在开头附近，免得聊天里提到也算。"""
    sound, no = NAMES.get(name) or NAMES["小白"]
    one = sound + (f"(?!{no})" if no else "")
    m = re.match(rf"^.{{0,6}}?{one}(?:{_GAP}(?:{one}|同学))*", text.strip())
    if not m:
        return None
    rest = text.strip()[m.end():]
    return re.sub(rf"^(?:{_GAP}(?:你好|您好|在吗|在不在|[啊呀哎诶呢]))*{_GAP}", "", rest).strip()
