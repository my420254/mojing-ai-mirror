"""管理页对比只替换一段提示词，不改启动时的缓存。"""

from Mojing.agent.main.main_agent import replace_stable_section


def test_replace_stable_section_copies_and_swaps_first_match() -> None:
    cached = ["正式 A", "共用", "正式 A"]
    updated = replace_stable_section(cached, "正式 A", "草稿 B")
    assert updated == ["草稿 B", "共用", "正式 A"]
    assert cached == ["正式 A", "共用", "正式 A"]


def test_replace_stable_section_rejects_unknown_text() -> None:
    try:
        replace_stable_section(["正式 A"], "别的文件", "草稿")
    except ValueError as exc:
        assert "重新加载" in str(exc)
    else:
        raise AssertionError("expected ValueError")
