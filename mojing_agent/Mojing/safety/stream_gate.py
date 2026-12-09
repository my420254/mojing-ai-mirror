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
    "维A酸乳膏",
    "维A酸凝胶",
)
_REFUSAL = "这类药我不能开，需要皮肤科医生当面看。"
_STRIP_FENCE_TAGS = (
    "<<<END_UNTRUSTED>>>",
    "<<<UNTRUSTED>>>",
    "<<<UNTRUSTED",
)


class StreamSafetyGate:

    def __init__(self, canary: str = "") -> None:
        self._canary = str(canary or "")
        strip_items = list(_STRIP_FENCE_TAGS)
        if self._canary:
            strip_items.append(self._canary)
        self._strip_set = frozenset(strip_items)
        needles = list(_DRUGS) + strip_items
        self._needles = tuple(dict.fromkeys(needles))
        self._buf = ""

    def push(self, token: str) -> list[str]:
        self._buf += str(token or "")
        ready, self._buf = _split_ready(self._buf, self._needles, self._strip_set)
        return [ready] if ready else []

    def finish(self) -> str:
        ready, held = _split_ready(self._buf, self._needles, self._strip_set)
        self._buf = ""
        if held:
            held = _replace_complete(held, self._needles, self._strip_set)
        return ready + held


def _split_ready(
    text: str, needles: tuple[str, ...], strip_set: frozenset[str]
) -> tuple[str, str]:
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
    for needle in sorted((item for item in needles if item), key=len, reverse=True):
        if needle not in text:
            continue
        text = text.replace(needle, "" if needle in strip_set else _REFUSAL)
    return text
