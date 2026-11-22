"""从一句话里认出「品牌 + 品类」这种具体瓶名。"""

import re

_CATEGORIES = (
    "身体乳",
    "精华",
    "面霜",
    "乳液",
    "防晒霜",
    "防晒乳",
    "防晒喷雾",
    "洁面",
    "化妆水",
    "眼霜",
    "洗面奶",
)
_GENERIC_NAMES = {
    "温和",
    "清爽",
    "保湿",
    "修护",
    "修复",
    "舒缓",
    "维稳",
    "日常",
    "通勤",
    "普通",
    "常规",
    "基础",
    "这个",
    "那个",
    "这类",
    "此类",
    "这种",
    "那种",
    "一瓶",
    "这瓶",
    "那瓶",
    "一款",
    "一些",
    "几款",
    "护肤",
    "好用",
    "推荐",
    "合适",
    "对应",
    "同类",
    "类似",
    "其他",
    "别的",
    "任何",
    "补水",
    "美白",
    "提亮",
    "去黄",
    "淡斑",
    "抗老",
    "抗初老",
    "抗氧化",
    "抗炎",
    "祛痘",
    "控油",
    "物理",
    "纯物理",
    "化学",
    "物化",
    "全波段",
    "高倍",
    "低倍",
    "轻薄",
    "轻盈",
    "水润",
    "滋润",
    "厚重",
    "哑光",
    "无油",
    "无酒精",
    "无香精",
    "无刺激",
    "低刺激",
    "低敏",
    "舒敏",
    "急救",
    "屏障",
    "免洗",
    "水洗",
    "单用",
    "叠加",
    "局部",
    "全脸",
    "夜间",
    "日间",
    "白天",
    "晚上",
    "早晚",
    "高浓度",
    "低浓度",
    "强效",
    "强清洁",
    "深层清洁",
    "清洁",
    "氨基酸",
    "皂基",
    "凝露",
    "啫喱",
    "凝胶",
    "多余",
    "剩余",
    "残留",
    "粘稠",
    "黏腻",
    "必须",
    "尽量",
    "重点",
    "外出",
    "出门",
    "户外",
    "室内",
    "主要",
    "核心",
    "这支",
    "那支",
    "这管",
    "那管",
    "这罐",
    "那罐",
    "这盒",
    "那盒",
    "某款",
    "某支",
    "某瓶",
    "录错",
    "指定",
    "面膜",
    "贴片",
    "片状",
    "表面",
    "脸部",
    "面部",
    "皮肤",
    "肌肤",
    "吸收",
    "洗掉",
    "冲掉",
    "擦掉",
    "剩下",
    "退货",
    "已退",
    "用完",
    "空瓶",
    "买错",
    "拆封",
    "开封",
    "水杨酸",
    "果酸",
    "壬二酸",
    "杏仁酸",
    "烟酰胺",
    "玻尿酸",
    "透明质酸",
    "神经酰胺",
    "积雪草",
    "泛醇",
    "角鲨烷",
    "依克多因",
    "二裂酵母",
    "玻色因",
    "视黄醇",
    "胶原蛋白",
    "胜肽",
    "多肽",
    "维生素C",
    "维C",
    "B5",
    "A醇",
    "VC",
    "VE",
    "硬核",
    "做好",
    "加强",
    "注意",
    "坚持",
    "及时",
    "涂好",
    "抹好",
    "擦好",
    "清爽挂",
    "温和型",
    "保湿型",
    "修护型",
    "控油型",
    "清爽型",
    "滋润型",
}
_GENERIC_COMPONENTS = (
    "温和",
    "清爽",
    "保湿",
    "修护",
    "修复",
    "舒缓",
    "维稳",
    "日常",
    "通勤",
    "普通",
    "基础",
    "补水",
    "美白",
    "提亮",
    "抗老",
    "抗炎",
    "祛痘",
    "控油",
    "物理",
    "化学",
    "物化",
    "高倍",
    "轻薄",
    "水润",
    "滋润",
    "哑光",
    "无油",
    "低敏",
    "舒敏",
    "急救",
    "屏障",
    "免洗",
    "氨基酸",
    "皂基",
    "凝露",
    "啫喱",
    "凝胶",
    "水杨酸",
    "果酸",
    "烟酰胺",
    "玻尿酸",
    "神经酰胺",
    "积雪草",
    "泛醇",
    "角鲨烷",
    "维C",
    "VC",
    "B5",
    "A醇",
    "视黄醇",
    "高浓度",
    "低浓度",
    "低刺激",
    "无酒精",
    "无香精",
    "一点",
    "一些",
    "类型",
    "这类",
    "这种",
    "那个",
    "这个",
    "自带",
    "手头",
    "现有",
    "这支",
    "那支",
    "这管",
    "那管",
    "这罐",
    "那罐",
    "某款",
    "录错",
    "对应",
    "指定",
    "面膜",
    "贴片",
    "脸部",
    "面部",
    "表面",
    "皮肤",
    "肌肤",
    "多余",
    "剩余",
    "残留",
    "粘稠",
    "黏腻",
    "洗掉",
    "冲掉",
    "剩下",
    "退货",
    "已退",
    "用完",
    "空瓶",
    "买错",
    "拆封",
    "开封",
)
_BOUNDARY_RE = re.compile(
    r"(?:涂抹|使用|补涂|建议|尝试|试试|选择|挑选|购买|更换|搭配|配合|叠加|推荐|做好|加强|注意|坚持|及时|停掉|停用|改用|换成|单用|"
    r"如果|要是|只要|觉得|感觉|担心|脸上|手里|柜里|之前|刚才|原本|现在|洗掉|冲掉|擦掉|"
    r"[的是用了在有涂抹擦洗买选换和与及或配])"
)
_PHRASE_RE = re.compile(
    r"(?P<name>[\u4e00-\u9fffA-Za-z0-9]{2,12})(?P<cat>" + "|".join(_CATEGORIES) + r")"
)


def _is_generic_modifier(name: str) -> bool:
    if name in _GENERIC_NAMES or len(name) < 2:
        return True
    if name.endswith(
        ("点", "些", "下", "层", "步", "完", "后", "前", "时", "里", "上", "中")
    ):
        return True
    rest = name
    for comp in _GENERIC_COMPONENTS:
        rest = rest.replace(comp, "")
    return len(rest) <= 1


def specific_product_phrases(text: str) -> list[str]:
    found: list[str] = []
    for match in _PHRASE_RE.finditer(str(text or "")):
        name = _BOUNDARY_RE.split(match.group("name"))[-1]
        if _is_generic_modifier(name):
            continue
        phrase = f"{name}{match.group('cat')}"
        if phrase not in found:
            found.append(phrase)
    return found


def phrase_supported(phrase: str, allowed: str) -> bool:
    if not allowed:
        return False
    if phrase in allowed:
        return True
    allowed_lower = allowed.lower()
    if phrase.lower() in allowed_lower:
        return True
    for category in _CATEGORIES:
        if phrase.endswith(category):
            name = phrase[: -len(category)]
            if not name:
                return False
            name_lower = name.lower()
            cat_lower = category.lower()
            if name_lower in allowed_lower and cat_lower in allowed_lower:
                return True
            # 允许同条产品记录内的合规简称/省略系列名（如「修丽可色修精华」匹配「修丽可植萃舒缓亮妍精华露（色修）」），
            # 通过按行与 JSON 对象边界切分单品记录，严格禁止跨不同产品的拼凑幻觉。
            if len(name) >= 4:
                chunks = re.split(r"[\n{}]+", allowed_lower)
                for chunk in chunks:
                    if cat_lower not in chunk:
                        continue
                    for cut in range(2, len(name) - 1):
                        if name_lower[:cut] in chunk and name_lower[cut:] in chunk:
                            return True
            return False
    return False
