"""Seed golden set for product-name alignment (author-written, NOT production labels).

Honest scope:
- CATALOG: ~44 well-known public skincare products. Only brand / official-style name /
  commonly used colloquial aliases are recorded. NO ingredient data is included
  (ingredient facts must come from the structured SkinVault service, never from here).
- Aliases are author-written from common usage and need human review before they are
  treated as ground truth.
- CASES: hand-written queries. Each has a category so metrics can be sliced.

Run `python -m eval.golden.product_data` to emit JSONL files next to this module.
"""

from __future__ import annotations

import json
from pathlib import Path

# (id, brand, name, aliases)
CATALOG: list[tuple[str, str, str, list[str]]] = [
    ("p01", "雅诗兰黛", "特润修护肌活精华露", ["小棕瓶", "棕瓶", "ANR", "小棕瓶精华"]),
    ("p02", "雅诗兰黛", "特润修护肌活眼部精华霜", ["小棕瓶眼霜", "棕瓶眼霜"]),
    ("p03", "兰蔻", "小黑瓶精华肌底液", ["小黑瓶", "黑瓶", "小黑瓶精华"]),
    ("p04", "兰蔻", "小黑瓶肌底精华眼霜", ["小黑瓶眼霜", "黑瓶眼霜"]),
    ("p05", "兰蔻", "玫瑰清滢柔肤水", ["粉水", "兰蔻粉水"]),
    ("p06", "兰蔻", "菁纯面霜", ["菁纯", "兰蔻菁纯"]),
    ("p07", "SK-II", "护肤精华露", ["神仙水", "青春露", "PITERA", "SK2神仙水"]),
    ("p08", "修丽可", "CE复合修护精华", ["修丽可CE", "CE精华", "修丽可维C", "早C精华"]),
    ("p09", "理肤泉", "B5多效修复霜", ["B5", "理肤泉B5", "B5面霜", "绷带霜"]),
    ("p10", "理肤泉", "特护清爽防晒乳", ["大哥大", "大哥大防晒", "理肤泉防晒"]),
    ("p11", "薇诺娜", "舒敏保湿特护霜", ["特护霜", "薇诺娜特护霜", "薇诺娜面霜"]),
    ("p12", "薇诺娜", "清透水感防晒乳", ["薇诺娜防晒", "薇诺娜防晒乳"]),
    ("p13", "珀莱雅", "红宝石精华", ["红宝石", "红宝石精华液"]),
    ("p14", "珀莱雅", "双抗精华", ["双抗", "双抗精华液"]),
    ("p15", "欧莱雅", "青春密码黑精华", ["黑精华", "青春密码", "欧莱雅黑精华"]),
    ("p16", "欧莱雅", "紫熨斗淡纹眼霜", ["紫熨斗", "紫熨斗眼霜"]),
    ("p17", "玉兰油", "光感小白瓶美白精华", ["小白瓶", "Olay小白瓶", "玉兰油小白瓶"]),
    ("p18", "玉兰油", "新生塑颜金纯面霜", ["大红瓶", "Olay大红瓶", "玉兰油大红瓶"]),
    ("p19", "海蓝之谜", "经典精华面霜", ["海蓝之谜面霜", "LaMer面霜", "蓝罐", "海蓝面霜"]),
    ("p20", "赫莲娜", "黑绷带面霜", ["黑绷带", "赫莲娜黑绷带"]),
    ("p21", "资生堂", "红妍肌活精华露", ["红腰子", "资生堂红腰子"]),
    ("p22", "资生堂", "新艳阳夏臻效水动力防晒乳", ["蓝胖子", "资生堂蓝胖子", "蓝胖子防晒"]),
    ("p23", "安热沙", "金装防晒乳", ["小金瓶", "安热沙小金瓶", "安耐晒小金瓶"]),
    ("p24", "科颜氏", "金盏花植萃爽肤水", ["金盏花水", "科颜氏金盏花", "金盏花爽肤水"]),
    ("p25", "科颜氏", "高保湿面霜", ["科颜氏面霜", "科颜氏高保湿霜"]),
    ("p26", "倩碧", "特效润肤露", ["黄油", "倩碧黄油", "倩碧乳液"]),
    ("p27", "雅漾", "舒护活泉水喷雾", ["大喷", "雅漾大喷", "雅漾喷雾", "雅漾大喷雾"]),
    ("p28", "适乐肤", "修护保湿润肤乳", ["C乳", "适乐肤C乳", "CeraVe乳液"]),
    ("p29", "玉泽", "皮肤屏障修护保湿霜", ["玉泽面霜", "玉泽屏障霜", "玉泽修护霜"]),
    ("p30", "敷尔佳", "透明质酸钠修复贴", ["白膜", "敷尔佳白膜", "敷尔佳面膜"]),
    ("p31", "谷雨", "光感美白修护焕能精华霜", ["谷雨美白霜", "谷雨光感美白霜", "谷雨精华霜"]),
    ("p32", "谷雨", "光感美白淡斑精华", ["谷雨美白精华", "谷雨淡斑精华"]),
    ("p33", "丸美", "小红笔眼部精华", ["小红笔", "丸美小红笔", "丸美眼霜"]),
    ("p34", "芙丽芳丝", "净润洗面霜", ["芙丽芳丝洗面奶", "芙丽洗面奶", "氨基酸洗面奶"]),
    ("p35", "珂润", "浸润保湿滋养乳霜", ["珂润面霜", "珂润乳霜"]),
    ("p36", "理肤泉", "每日隔离防晒乳", ["理肤泉隔离", "理肤泉隔离霜"]),
    ("p37", "薇诺娜", "舒敏保湿修护精华液", ["薇诺娜精华", "薇诺娜修护精华"]),
    ("p38", "珀莱雅", "红宝石面霜", ["红宝石面霜", "珀莱雅面霜"]),
    ("p39", "欧莱雅", "复颜玻尿酸水光充盈面霜", ["欧莱雅玻尿酸面霜", "欧莱雅水光霜"]),
    ("p40", "资生堂", "悦薇珀翡紧颜亮肤乳", ["悦薇乳液", "资生堂悦薇"]),
    ("p41", "雅诗兰黛", "白金级鱼子酱精华面霜", ["雅诗兰黛鱼子酱面霜", "鱼子酱面霜"]),
    ("p42", "兰蔻", "超未来肌底精华", ["兰蔻小黑瓶二代", "超未来精华"]),
    ("p43", "科颜氏", "白泥净致面膜", ["白泥面膜", "科颜氏白泥"]),
    ("p44", "修丽可", "紫米精华", ["修丽可紫米", "紫米精华"]),
]

# kinds: official / alias / partial / confusable / coref / scoped / ambiguous / negative
# case tuple: (id, kind, query, history, gold_ids, scope_ids_or_None)
# history: list of (role, text) = the recent turns the rewriter may use for coreference.
# gold_ids empty list => expected abstain (no catalog product should be returned).
_H = lambda *turns: [list(t) for t in turns]

CASES: list[tuple] = [
    # --- official: full official-style name
    ("c001", "official", "雅诗兰黛特润修护肌活精华露", [], ["p01"], None),
    ("c002", "official", "兰蔻小黑瓶精华肌底液怎么样", [], ["p03"], None),
    ("c003", "official", "理肤泉B5多效修复霜能用吗", [], ["p09"], None),
    ("c004", "official", "薇诺娜舒敏保湿特护霜", [], ["p11"], None),
    ("c005", "official", "珀莱雅双抗精华好用吗", [], ["p14"], None),
    ("c006", "official", "海蓝之谜经典精华面霜", [], ["p19"], None),
    ("c007", "official", "资生堂红妍肌活精华露", [], ["p21"], None),
    ("c008", "official", "安热沙金装防晒乳", [], ["p23"], None),
    ("c009", "official", "谷雨光感美白修护焕能精华霜", [], ["p31"], None),
    ("c010", "official", "科颜氏金盏花植萃爽肤水", [], ["p24"], None),
    # --- alias: colloquial nicknames
    ("c011", "alias", "我那个小棕瓶还能用吗", [], ["p01"], None),
    ("c012", "alias", "神仙水敏感肌能擦吗", [], ["p07"], None),
    ("c013", "alias", "小白瓶可以早晚用吗", [], ["p17"], None),
    ("c014", "alias", "大红瓶面霜适合干皮吗", [], ["p18"], None),
    ("c015", "alias", "红腰子要不要晚上用", [], ["p21"], None),
    ("c016", "alias", "蓝胖子防晒能防水吗", [], ["p22"], None),
    ("c017", "alias", "小金瓶一次涂多少", [], ["p23"], None),
    ("c018", "alias", "大哥大防晒会闷痘吗", [], ["p10"], None),
    ("c019", "alias", "黑绷带真的值得买吗", [], ["p20"], None),
    ("c020", "alias", "黄油乳液油皮能用吗", [], ["p26"], None),
    ("c021", "alias", "大喷喷完要擦干吗", [], ["p27"], None),
    ("c022", "alias", "C乳孕期能用吗", [], ["p28"], None),
    ("c023", "alias", "白膜每天敷可以吗", [], ["p30"], None),
    ("c024", "alias", "粉水是爽肤水还是化妆水", [], ["p05"], None),
    ("c025", "alias", "红宝石精华早上能用吗", [], ["p13"], None),
    ("c026", "alias", "黑精华和红腰子叠加行吗", [], ["p15", "p21"], None),
    ("c027", "alias", "绷带霜红血丝能修复吗", [], ["p09"], None),
    ("c028", "alias", "早C精华怎么搭配防晒", [], ["p08"], None),
    ("c029", "alias", "蓝罐面霜会不会太油", [], ["p19"], None),
    ("c030", "alias", "紫熨斗眼霜多大年龄开始用", [], ["p16"], None),
    ("c031", "alias", "小红笔眼部能每天涂吗", [], ["p33"], None),
    ("c032", "alias", "氨基酸洗面奶一天洗几次", [], ["p34"], None),
    ("c033", "alias", "特护霜刷酸后能用吗", [], ["p11"], None),
    ("c034", "alias", "金盏花水湿敷可以吗", [], ["p24"], None),
    ("c035", "alias", "玉泽屏障霜多久见效", [], ["p29"], None),
    # --- partial / typo
    ("c036", "partial", "理肤全B5", [], ["p09"], None),
    ("c037", "partial", "雅诗兰戴小棕瓶", [], ["p01"], None),
    ("c038", "partial", "兰寇小黑瓶", [], ["p03"], None),
    ("c039", "partial", "薇诺娜特护", [], ["p11"], None),
    ("c040", "partial", "珀莱亚双抗", [], ["p14"], None),
    ("c041", "partial", "资生堂蓝胖", [], ["p22"], None),
    ("c042", "partial", "科颜氏金盏花", [], ["p24"], None),
    ("c043", "partial", "安耐晒金瓶", [], ["p23"], None),
    ("c044", "partial", "谷雨美白", [], ["p31", "p32"], None),
    ("c045", "partial", "SK2神仙水", [], ["p07"], None),
    # --- confusable: same family, must pick the right member
    ("c046", "confusable", "小棕瓶眼霜", [], ["p02"], None),
    ("c047", "confusable", "小棕瓶精华", [], ["p01"], None),
    ("c048", "confusable", "小黑瓶眼霜", [], ["p04"], None),
    ("c049", "confusable", "小黑瓶精华", [], ["p03"], None),
    ("c050", "confusable", "红宝石面霜", [], ["p38"], None),
    ("c051", "confusable", "红宝石精华", [], ["p13"], None),
    ("c052", "confusable", "薇诺娜防晒", [], ["p12"], None),
    ("c053", "confusable", "薇诺娜精华", [], ["p37"], None),
    ("c054", "confusable", "谷雨精华霜", [], ["p31"], None),
    ("c055", "confusable", "谷雨淡斑精华", [], ["p32"], None),
    ("c056", "confusable", "理肤泉隔离", [], ["p36"], None),
    ("c057", "confusable", "理肤泉防晒", [], ["p10"], None),
    # --- coref: pronoun resolved only with chat history
    ("c058", "coref", "它适合敏感肌吗",
     _H(("user", "理肤泉B5怎么样"), ("assistant", "理肤泉B5多效修复霜主打修护屏障。")), ["p09"], None),
    ("c059", "coref", "这个能和防晒一起用吗",
     _H(("user", "我想买个神仙水"), ("assistant", "SK-II护肤精华露是常见的精华水。")), ["p07"], None),
    ("c060", "coref", "刚才那个孕妇能用吗",
     _H(("user", "红腰子怎么样"), ("assistant", "资生堂红妍肌活精华露偏抗老。")), ["p21"], None),
    ("c061", "coref", "它和小白瓶能叠加吗",
     _H(("user", "我在用大红瓶"), ("assistant", "玉兰油新生塑颜金纯面霜偏滋润抗老。")), ["p18", "p17"], None),
    ("c062", "coref", "那这款油皮夏天能用吗",
     _H(("user", "黄油适合我吗"), ("assistant", "倩碧特效润肤露质地偏清爽。")), ["p26"], None),
    ("c063", "coref", "上一个说的那款多少钱",
     _H(("user", "推荐个防晒"), ("assistant", "可以考虑安热沙金装防晒乳，也就是小金瓶。")), ["p23"], None),
    ("c064", "coref", "它要放冰箱吗",
     _H(("user", "我买了修丽可CE"), ("assistant", "修丽可CE复合修护精华建议避光保存。")), ["p08"], None),
    ("c065", "coref", "这瓶用完还能续购吗",
     _H(("user", "薇诺娜特护霜快用完了"), ("assistant", "薇诺娜舒敏保湿特护霜可以回购。")), ["p11"], None),
    ("c066", "coref", "它会致痘吗",
     _H(("user", "珀莱雅红宝石面霜怎么样"), ("assistant", "珀莱雅红宝石面霜偏抗老滋润。")), ["p38"], None),
    ("c067", "coref", "那个可以孕期用吗",
     _H(("user", "玉泽屏障霜有用吗"), ("assistant", "玉泽皮肤屏障修护保湿霜偏舒缓保湿。")), ["p29"], None),
    ("c068", "coref", "第一个和第二个哪个好",
     _H(("user", "对比小黑瓶和小棕瓶"), ("assistant", "兰蔻小黑瓶和雅诗兰黛小棕瓶都是经典精华。")), ["p03", "p01"], None),
    ("c069", "coref", "它的眼霜版本呢",
     _H(("user", "小棕瓶精华怎么样"), ("assistant", "雅诗兰黛特润修护肌活精华露口碑很好。")), ["p02"], None),
    # --- scoped: describe an item inside the user's own cabinet
    ("c070", "scoped", "柜子里那个防晒", [], ["p22"], ["p01", "p07", "p22", "p28", "p33"]),
    ("c071", "scoped", "我柜子里的眼霜", [], ["p33"], ["p01", "p07", "p22", "p28", "p33"]),
    ("c072", "scoped", "柜子里那瓶乳液", [], ["p28"], ["p01", "p07", "p22", "p28", "p33"]),
    ("c073", "scoped", "我那个精华水", [], ["p07"], ["p01", "p07", "p22", "p28", "p33"]),
    ("c074", "scoped", "柜里的面霜", [], ["p29"], ["p29", "p10", "p13", "p24", "p30"]),
    ("c075", "scoped", "柜子里的防晒乳", [], ["p10"], ["p29", "p10", "p13", "p24", "p30"]),
    ("c076", "scoped", "柜子里那个爽肤水", [], ["p24"], ["p29", "p10", "p13", "p24", "p30"]),
    ("c077", "scoped", "柜子里的面膜", [], ["p30"], ["p29", "p10", "p13", "p24", "p30"]),
    # --- ambiguous: brand only, several valid answers (any hit counts)
    ("c078", "ambiguous", "雅诗兰黛那个", [], ["p01", "p02", "p41"], None),
    ("c079", "ambiguous", "兰蔻的产品", [], ["p03", "p04", "p05", "p06", "p42"], None),
    ("c080", "ambiguous", "科颜氏那个", [], ["p24", "p25", "p43"], None),
    ("c081", "ambiguous", "理肤泉的", [], ["p09", "p10", "p36"], None),
    # --- negative: nothing in the catalog should be returned (expected abstain)
    ("c082", "negative", "某不知名牌子的神奇面霜", [], [], None),
    ("c083", "negative", "今天天气怎么样", [], [], None),
    ("c084", "negative", "帮我订一杯咖啡", [], [], None),
    ("c085", "negative", "我想学做番茄炒蛋", [], [], None),
    ("c086", "negative", "介绍一下你自己", [], [], None),
    ("c087", "negative", "我的快递到哪了", [], [], None),
    ("c088", "negative", "推荐一部好看的电影", [], [], None),
    ("c089", "negative", "怎么修电脑蓝屏", [], [], None),
    ("c090", "negative", "我最近睡不好怎么办", [], [], None),
    ("c091", "negative", "XX牌祛痘神器", [], [], None),
]


def emit(out_dir: Path | None = None) -> None:
    out = out_dir or Path(__file__).parent
    with (out / "product_catalog.jsonl").open("w", encoding="utf-8") as f:
        for pid, brand, name, aliases in CATALOG:
            f.write(json.dumps({"id": pid, "brand": brand, "name": name, "aliases": aliases}, ensure_ascii=False) + "\n")
    with (out / "product_resolve.jsonl").open("w", encoding="utf-8") as f:
        for cid, kind, query, history, gold, scope in CASES:
            f.write(json.dumps({"id": cid, "kind": kind, "query": query, "history": history,
                                "gold_ids": gold, "scope_ids": scope}, ensure_ascii=False) + "\n")
    print(f"catalog={len(CATALOG)} cases={len(CASES)}")


if __name__ == "__main__":
    emit()
