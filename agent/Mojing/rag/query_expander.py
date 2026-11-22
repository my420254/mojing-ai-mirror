"""皮肤科与检验医学查询扩展、Self-Query 时间/分面约束抽取及查询清洗模块。"""

from __future__ import annotations

from dataclasses import dataclass
import re

# 通用领域品牌/俗称 -> 通用成分/临床医学同义词映射表（不绑定任何特定个体用户）
_DOMAIN_SYNONYMS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("达芙文", "阿达帕林"), "阿达帕林 维A酸"),
    (("泰尔丝", "异维a酸", "异维A酸"), "异维A酸 维A酸"),
    (("班赛", "过氧苯甲酰"), "过氧苯甲酰"),
    (("优甲乐", "左甲状腺素"), "左甲状腺素钠 TSH 甲状腺"),
    (("维生素b3", "烟酸", "烟酰胺"), "烟酰胺 维生素B3"),
    (("谷丙转氨酶", "alt"), "ALT 丙氨酸氨基转移酶 肝功能"),
    (("谷草转氨酶", "ast"), "AST 天门冬氨酸氨基转移酶 肝功能"),
    (("促甲状腺激素", "tsh"), "TSH 促甲状腺激素 甲状腺"),
    (("卡松", "mit", "cmit"), "MIT CMIT 甲基异噻唑啉酮 防腐剂"),
    (("早c晚a", "视黄醇", "a醇"), "视黄醇 维A酸"),
    (("维生素d", "vd", "维d"), "25-羟基维生素D 维生素D"),
    (("光子嫩肤", "m22", "ipl"), "光子嫩肤 M22"),
)

_CN_STOPWORDS_RE = re.compile(
    r"(请问|一下|我想问|帮我看看|帮我查查|我之前|我以前|我的|现在|目前|怎么|为什么|哪些|什么|是不是|能不能|可以吗|吗|呢|啊|的|了)"
)

_EXPLICIT_ISO_DATE_RE = re.compile(r"(202[4-9])-(\d{1,2})-(\d{1,2})")
_CN_MONTH_DAY_RE = re.compile(r"(?:(202[4-9])\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?")
_CN_YEAR_RE = re.compile(r"(202[4-9])\s*年")
_CN_MONTH_ONLY_RE = re.compile(r"(?<!\d)(1[0-2]|0?[1-9])\s*月(?!\s*\d)")
_CODE_TOKEN_RE = re.compile(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+){1,4}\b")

_TIME_WINDOW_MAP: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("下午两点前", "下午2点前", "14点前", "两点前", "2点前"), ("t12:", "t13:")),
    (("凌晨", "半夜"), ("t00:", "t01:", "t02:", "t03:")),
    (("上午", "早上", "早晨"), ("t07:", "t08:", "t09:", "t10:", "t11:")),
    (("下午",), ("t13:", "t14:", "t15:", "t16:", "t17:", "t18:")),
    (("晚上", "夜间", "晚间"), ("t19:", "t20:", "t21:", "t22:", "t23:")),
)

_FACET_PATTERNS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("日记", "diary"), ("每日肌肤日记", "diary")),
    (("10项", "十项", "深度测肤"), ("10项面部发现", "深度测肤", "detail")),
    (("轻熟肌",), ("轻熟肌",)),
    (("年轻肌",), ("年轻肌",)),
    (("首次", "初次", "第一次"), ("首次基线", "首次", "first")),
    (("斑贴", "过敏原"), ("斑贴", "强阳性", "patch")),
    (("基线",), ("基线",)),
    (("防腐剂",), ("防腐剂", "mit", "甲基异噻唑啉酮")),
)

_BLOB_EXPLICIT_DATE_RE = re.compile(r"(202[4-9]-\d{2}-\d{2})|(?:^|[_\-/])(1[0-2]\d{2}|0[1-9]\d{2})(?=[_.\-])")
_BLOB_EXPLICIT_MONTH_RE = re.compile(r"(202[4-9]-\d{2})(?=-\d{2}|\b)")


@dataclass(frozen=True, slots=True)
class SelfQueryConstraints:
    """从自然语言查询中解析出的结构化时间与文档分面（Facet）约束条件。"""

    must_date_tokens: tuple[str, ...] = ()
    must_year_tokens: tuple[str, ...] = ()
    time_prefix_tokens: tuple[str, ...] = ()
    facet_tokens: tuple[str, ...] = ()
    doc_like_patterns: tuple[str, ...] = ()
    focus_query: str = ""

    @property
    def has_constraints(self) -> bool:
        return bool(
            self.must_date_tokens
            or self.must_year_tokens
            or self.time_prefix_tokens
            or self.facet_tokens
        )


def extract_self_query_constraints(query: str) -> SelfQueryConstraints:
    """抽取查询中的时间约束（具体日期/月份/年份/时段）与报告/文档类型分面过滤条件。"""
    raw = str(query or "").strip()
    if not raw:
        return SelfQueryConstraints()
    low = raw.lower()

    date_tokens: list[str] = []
    year_tokens: list[str] = []
    doc_like_patterns: list[str] = []

    ym_iso = _EXPLICIT_ISO_DATE_RE.search(raw)
    if ym_iso:
        yy, mm, dd = int(ym_iso.group(1)), int(ym_iso.group(2)), int(ym_iso.group(3))
        iso = f"{yy:04d}-{mm:02d}-{dd:02d}"
        mmdd = f"{mm:02d}{dd:02d}"
        date_tokens.extend([iso, f"{mm:02d}-{dd:02d}", mmdd, f"{mm}月{dd}日"])
        year_tokens.append(f"{yy:04d}")
        doc_like_patterns.extend([f"%{mmdd}%", f"%{iso}%"])
    else:
        cn_md = _CN_MONTH_DAY_RE.search(raw)
        if cn_md:
            yy_s = cn_md.group(1) or "2026"
            yy, mm, dd = int(yy_s), int(cn_md.group(2)), int(cn_md.group(3))
            if 1 <= mm <= 12 and 1 <= dd <= 31:
                iso = f"{yy:04d}-{mm:02d}-{dd:02d}"
                mmdd = f"{mm:02d}{dd:02d}"
                date_tokens.extend([iso, f"{mm:02d}-{dd:02d}", mmdd, f"{mm}月{dd}日"])
                if cn_md.group(1):
                    year_tokens.append(f"{yy:04d}")
                doc_like_patterns.extend([f"%{mmdd}%", f"%{iso}%"])
        else:
            for ym in _CN_YEAR_RE.finditer(raw):
                y_str = ym.group(1)
                if y_str not in year_tokens:
                    year_tokens.append(y_str)
                    doc_like_patterns.append(f"%{y_str}%")
            cn_m = _CN_MONTH_ONLY_RE.search(raw)
            if cn_m:
                mm = int(cn_m.group(1))
                if 1 <= mm <= 12:
                    yy_s = year_tokens[0] if year_tokens else "2026"
                    iso_ym = f"{yy_s}-{mm:02d}"
                    date_tokens.extend([iso_ym, f"-{mm:02d}-", f"{mm}月", f"{mm:02d}月"])
                    doc_like_patterns.extend([f"%{iso_ym}%", f"%{mm}月%"])

    time_tokens: list[str] = []
    for cues, prefixes in _TIME_WINDOW_MAP:
        if any(c in low for c in cues):
            for p in prefixes:
                if p not in time_tokens:
                    time_tokens.append(p)
            break

    facet_tokens: list[str] = []
    for cues, expanded_facets in _FACET_PATTERNS:
        if any(c in low for c in cues):
            for ft in expanded_facets:
                if ft.lower() not in facet_tokens:
                    facet_tokens.append(ft.lower())
    code_tokens = [c.lower() for c in _CODE_TOKEN_RE.findall(raw)]

    focus_parts = list(dict.fromkeys([*date_tokens[:2], *year_tokens[:1], *code_tokens[:2], *facet_tokens[:6]]))
    return SelfQueryConstraints(
        must_date_tokens=tuple(dict.fromkeys(t.lower() for t in date_tokens)),
        must_year_tokens=tuple(dict.fromkeys(t.lower() for t in year_tokens)),
        time_prefix_tokens=tuple(dict.fromkeys(t.lower() for t in time_tokens)),
        facet_tokens=tuple(dict.fromkeys(t.lower() for t in facet_tokens)),
        doc_like_patterns=tuple(dict.fromkeys(doc_like_patterns)),
        focus_query=" ".join(focus_parts).strip(),
    )


def score_self_query_match(
    constraints: SelfQueryConstraints, blob_text: str
) -> tuple[float, bool]:
    """计算候选文本的 ``(rrf_adjustment, satisfies_primary_constraints)`` 约束匹配评分与惩罚项。"""
    if not constraints.has_constraints:
        return 0.0, True

    low = (blob_text or "").lower()
    adj = 0.0
    date_ok = True
    facet_ok = True

    if constraints.must_date_tokens:
        if any(tok in low for tok in constraints.must_date_tokens):
            adj += 0.035
        else:
            date_ok = False
            # 若同源其他日期的报告存在明确冲突的日期/月份，施加负向偏置降权
            if _BLOB_EXPLICIT_DATE_RE.search(low) or _BLOB_EXPLICIT_MONTH_RE.search(low):
                adj -= 0.025
    elif constraints.must_year_tokens:
        if any(y in low for y in constraints.must_year_tokens):
            adj += 0.020
        else:
            date_ok = False
            if re.search(r"\b202[4-9]\b", low):
                adj -= 0.015

    if constraints.time_prefix_tokens:
        if any(tp in low for tp in constraints.time_prefix_tokens):
            adj += 0.020
        elif re.search(r"t\d{2}:\d{2}", low):
            adj -= 0.012

    if constraints.facet_tokens:
        matched_facets = sum(1 for ft in constraints.facet_tokens if ft in low)
        if matched_facets > 0:
            ratio = matched_facets / float(len(constraints.facet_tokens))
            adj += 0.032 * ratio
        else:
            facet_ok = False

    return round(adj, 6), (date_ok and facet_ok)


def expand_query(query: str) -> tuple[str, str]:
    """生成注入皮肤科/检验同义词与 ISO 日期格式的 ``(semantic_query, lexical_query)`` 双路查询。"""
    raw = str(query or "").strip()
    if not raw:
        return "", ""

    low = raw.lower()
    expansions: list[str] = []
    for triggers, extra in _DOMAIN_SYNONYMS:
        if any(t in low for t in triggers):
            expansions.append(extra)

    sq = extract_self_query_constraints(raw)
    for dt in sq.must_date_tokens[:3]:
        if dt.lower() not in low:
            expansions.append(dt)
    for ft in sq.facet_tokens[:4]:
        if ft.lower() not in low:
            expansions.append(ft)

    cleaned = _CN_STOPWORDS_RE.sub(" ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip() or raw

    if not expansions:
        return raw, cleaned

    extra_str = " ".join(dict.fromkeys(expansions))
    return f"{raw} ({extra_str})", f"{cleaned} {extra_str}"
