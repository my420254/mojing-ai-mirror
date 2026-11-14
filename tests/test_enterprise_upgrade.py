import pytest
import asyncio
from Mojing.api.bargein_filter import BargeInDecision, CascadeBargeInEngine
from simpleclaw.runtime.side_effects import SideEffectBuffer, StagedSideEffect


class TestCascadeBargeInEngine:
    def test_passive_backchannels(self):
        # 纯语气附和词 -> 判定为 PASSIVE_LISTEN（不打断）
        assert CascadeBargeInEngine.evaluate("嗯") == BargeInDecision.PASSIVE_LISTEN
        assert CascadeBargeInEngine.evaluate("嗯嗯~") == BargeInDecision.PASSIVE_LISTEN
        assert CascadeBargeInEngine.evaluate("好的。") == BargeInDecision.PASSIVE_LISTEN
        assert CascadeBargeInEngine.evaluate("对的") == BargeInDecision.PASSIVE_LISTEN
        assert CascadeBargeInEngine.evaluate("行啊") == BargeInDecision.PASSIVE_LISTEN
        assert CascadeBargeInEngine.evaluate("听着呢") == BargeInDecision.PASSIVE_LISTEN

    def test_hard_stops(self):
        # 紧急阻断词 -> 判定为 IMMEDIATE_STOP（0ms 叫停）
        assert CascadeBargeInEngine.evaluate("别说了") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("别讲了") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("停下") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("停止") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("停一下") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("闭嘴") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("打住打住") == BargeInDecision.IMMEDIATE_STOP
        assert CascadeBargeInEngine.evaluate("stop") == BargeInDecision.IMMEDIATE_STOP

    def test_transitions_break_backchannel_illusion(self):
        # 即使带有“好/嗯”，但含有转折或疑问 -> 判定为 INTENT_SHIFT（真打断）
        assert CascadeBargeInEngine.evaluate("好，那如果是敏感肌能用吗？") == BargeInDecision.INTENT_SHIFT
        assert CascadeBargeInEngine.evaluate("嗯，不过我想换一个") == BargeInDecision.INTENT_SHIFT
        assert CascadeBargeInEngine.evaluate("对，但是太贵了") == BargeInDecision.INTENT_SHIFT
        assert CascadeBargeInEngine.evaluate("我想问这个多少钱？") == BargeInDecision.INTENT_SHIFT

    def test_full_new_query(self):
        # 正常长句子新提问 -> 判定为 INTENT_SHIFT
        assert CascadeBargeInEngine.evaluate("今天天气怎么样") == BargeInDecision.INTENT_SHIFT
        assert CascadeBargeInEngine.evaluate("帮我把色修精华放进护肤柜") == BargeInDecision.INTENT_SHIFT


@pytest.mark.asyncio
class TestSideEffectBuffer:
    async def test_staged_commit_on_success(self):
        buffer = SideEffectBuffer()
        committed_actions = []

        async def fake_commit(payload):
            committed_actions.append(payload["item"])

        buffer.stage(
            action="add_cabinet",
            payload={"item": "面霜"},
            commit_fn=fake_commit,
        )
        assert buffer.staged_count == 1
        assert len(committed_actions) == 0

        # 对话平稳播报完成，触发 commit_all
        await buffer.commit_all()
        assert len(committed_actions) == 1
        assert committed_actions[0] == "面霜"
        assert buffer.staged_count == 0

    async def test_staged_abort_on_interrupt(self):
        buffer = SideEffectBuffer()
        committed_actions = []
        rolled_back_actions = []

        async def fake_commit(payload):
            committed_actions.append(payload["item"])

        async def fake_rollback(payload):
            rolled_back_actions.append(payload["item"])

        buffer.stage(
            action="add_cabinet",
            payload={"item": "精华"},
            commit_fn=fake_commit,
            rollback_fn=fake_rollback,
        )
        assert buffer.staged_count == 1

        # 遭遇用户打断，触发 abort_all
        await buffer.abort_all()
        assert len(committed_actions) == 0  # 物理库未发生写入！
        assert len(rolled_back_actions) == 1
        assert rolled_back_actions[0] == "精华"
        assert buffer.staged_count == 0
