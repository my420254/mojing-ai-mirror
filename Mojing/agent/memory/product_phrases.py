"""从一句话里认出「品牌 + 品类」这种具体瓶名。"""

import re


_CATEGORIES = ("身体乳", "精华", "面霜", "乳液", "防晒霜", "防晒", "洁面", "化妆水", "眼霜", "洗面奶")
_GENERIC_NAMES = {
    "温和", "清爽", "保湿", "修护", "舒缓", "日常", "普通", "这个", "那个",
    "一瓶", "这瓶", "那瓶", "护肤", "好用", "推荐", "合适",
    "补水", "美白", "抗老", "控油", "物理", "化学", "高倍", "轻薄",
}
_BOUNDARY_RE = re.compile(
    r"(?:涂抹|使用|补涂|建议|尝试|试试|选择|挑选|购买|更换|搭配|推荐|"
    r"[的是用了在有涂抹擦洗买选换和与及或])"
)
_PHRASE_RE = re.compile(
    r"(?P<name>[\u4e00-\u9fffA-Za-z0-9]{2,12})(?P<cat>" + "|".join(_CATEGORIES) + r")"
)


def specific_product_phrases(text: str) -> list[str]:
    found: list[str] = []
    for match in _PHRASE_RE.finditer(str(text or "")):
        name = _BOUNDARY_RE.split(match.group("name"))[-1]
        if name in _GENERIC_NAMES or len(name) < 2:
            continue
        phrase = f"{name}{match.group('cat')}"
        if phrase not in found:
            found.append(phrase)
    return found


def phrase_supported(phrase: str, allowed: str) -> bool:
    if phrase in allowed:
        return True
    for category in _CATEGORIES:
        if phrase.endswith(category):
            name = phrase[: -len(category)]
            return bool(name) and name in allowed and category in allowed
    return False
