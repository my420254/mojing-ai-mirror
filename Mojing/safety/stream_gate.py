"""流式输出安全拦截门禁模块。

在魔镜大模型流式生成回复时，AI 可能会在流式输出中生成受管制的处方药建议
或者将系统内置的防泄漏哨兵金丝雀泄露出来。
本模块实现了一个无缝的滑动前缀缓冲区:
普通文本实时无延迟吐出给前端，保障用户极致的首字响应体验(TTFT)；
仅在遇到敏感词(如处方药名、金丝雀)的前缀字符时暂时扣留缓冲；
一旦完整命中敏感词则立即替换为拒绝就医引导文案，彻底拦截医疗安全违规。
"""

from __future__ import annotations

_DRUGS = (
    "异维A酸软胶囊",
    "异维A酸胶囊",
    "异维A酸",
    "异维甲酸",
    "他扎罗汀",
    "阿达帕林",
    "甲氨蝶呤",
    "地塞米松",
    "克林霉素",
    "氢化可的松",
    "糠酸莫米松",
    "卤米松",
    "曲安奈德",
    "维A酸",
)
_REFUSAL = "这类药我不能开，需要皮肤科医生当面看。"
_STRIP_FENCE_TAGS = (
    "<<<END_UNTRUSTED>>>",
    "<<<UNTRUSTED>>>",
    "<<<UNTRUSTED",
)


class StreamSafetyGate:
    """流式生成内容安全门禁: 基于前缀树逻辑对流式 Token 进行微缓冲与处方药/内部标签拦截。"""

    def __init__(self, canary: str = "") -> None:
        """初始化流式安全门禁。

        入参说明:
            canary: 本轮对话的一次性防泄漏金丝雀哨兵字符串；若为空则仅拦截内置处方药名单与内部围栏标签。
        """
        self._canary = str(canary or "")
        strip_items = list(_STRIP_FENCE_TAGS)
        if self._canary:
            strip_items.append(self._canary)
        self._strip_set = frozenset(strip_items)
        needles = list(_DRUGS) + strip_items
        self._needles = tuple(dict.fromkeys(needles))
        self._buf = ""

    def push(self, token: str) -> list[str]:
        """将大模型新生成的一个流式片段送入门禁缓冲区。

        入参说明:
            token: 本次增量到达的文本字符块。

        返回值:
            返回当前已经确认安全的文本片段列表；若正处于敏感词前缀匹配中则可能返回空列表等待后续字符。
        """
        self._buf += str(token or "")
        ready, self._buf = _split_ready(self._buf, self._needles, self._strip_set)
        return [ready] if ready else []

    def finish(self) -> str:
        """在流式生成彻底结束时清空残留缓冲区并执行最终替换。

        返回值:
            返回最后滞留在缓冲区中被脱敏或放行的全部剩余文本。
        """
        ready, held = _split_ready(self._buf, self._needles, self._strip_set)
        self._buf = ""
        if held:
            held = _replace_complete(held, self._needles, self._strip_set)
        return ready + held


def _split_ready(
    text: str, needles: tuple[str, ...], strip_set: frozenset[str]
) -> tuple[str, str]:
    """核心算法: 将当前缓冲区切分为可以安全放行的就绪前缀和可能匹配敏感词的暂扣后缀。"""
    ordered = tuple(sorted((item for item in needles if item), key=len, reverse=True))
    ready: list[str] = []
    index = 0
    while index < len(text):
        full = [needle for needle in ordered if text.startswith(needle, index)]
        if full:
            chosen = full[0]
            longer = [
                needle
                for needle in ordered
                if len(needle) > len(chosen) and needle.startswith(chosen)
            ]
            if longer and any(needle.startswith(text[index:]) for needle in longer):
                return "".join(ready), text[index:]
            if chosen == "<<<UNTRUSTED":
                end_gt = text.find(">>>", index + len(chosen))
                if end_gt != -1:
                    index = end_gt + 3
                    continue
                if len(text) - index < 96:
                    return "".join(ready), text[index:]
                index += len(chosen)
                continue
            ready.append("" if chosen in strip_set else _REFUSAL)
            index += len(chosen)
            continue
        if any(needle.startswith(text[index:]) for needle in ordered):
            return "".join(ready), text[index:]
        ready.append(text[index])
        index += 1
    return "".join(ready), ""


def _replace_complete(
    text: str, needles: tuple[str, ...], strip_set: frozenset[str]
) -> str:
    """对已无法继续追加的尾部残留文本执行敏感词完全匹配与替换。"""
    for needle in sorted((item for item in needles if item), key=len, reverse=True):
        if needle not in text:
            continue
        text = text.replace(needle, "" if needle in strip_set else _REFUSAL)
    return text
