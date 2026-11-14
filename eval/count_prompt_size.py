from pathlib import Path

from Mojing.config import load_compliance, load_stable_sections
from Mojing.skills import get_main_skill_registry

root = Path("Mojing/workspace/device")
for path in sorted(root.rglob("*.md")):
    text = path.read_text(encoding="utf-8")
    print(f"{path}: chars={len(text)}")
compliance = load_compliance()
print("compliance chars", len(compliance))
sections = load_stable_sections("novice", "device")
print("device novice sections", len(sections), "chars", sum(len(part) for part in sections))
index = get_main_skill_registry().render_index() or ""
print("skill index chars", len(index))
print("stable plus index", sum(len(part) for part in sections) + len(index))
