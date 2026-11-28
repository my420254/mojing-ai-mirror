"""统一架构收口评测入口（run_convergence_eval.py）边界、防覆盖锁与真实统计测试。"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

AGENT_ROOT = Path(__file__).resolve().parents[2]
EVAL_RUNNER_PY = AGENT_ROOT / "eval" / "run_convergence_eval.py"


def _load_eval_runner():
    assert EVAL_RUNNER_PY.is_file(), f"缺少统一评测入口脚本: {EVAL_RUNNER_PY}"
    spec = importlib.util.spec_from_file_location("run_convergence_eval", EVAL_RUNNER_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_convergence_eval"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestOverwriteProtectionLock:
    """验证防误覆盖保护锁：已封存基线文件在未传 --force-overwrite 时严禁被覆盖。"""

    def test_refuses_to_overwrite_existing_json_or_md_without_force_flag(
        self, tmp_path: Path
    ) -> None:
        runner = _load_eval_runner()
        out_json = tmp_path / "baseline.json"
        out_md = tmp_path / "baseline.md"
        sentinel = '{"sealed": true}\n'
        out_json.write_text(sentinel, encoding="utf-8")

        with pytest.raises(FileExistsError):
            runner.ensure_output_paths_writable(
                out_json=out_json, out_md=out_md, force_overwrite=False
            )
        assert out_json.read_text(encoding="utf-8") == sentinel

        # 允许 --force-overwrite 显式放行
        runner.ensure_output_paths_writable(
            out_json=out_json, out_md=out_md, force_overwrite=True
        )

    def test_cli_exits_nonzero_immediately_when_target_report_exists(
        self, tmp_path: Path
    ) -> None:
        assert EVAL_RUNNER_PY.is_file(), f"缺少统一评测入口脚本: {EVAL_RUNNER_PY}"
        out_json = tmp_path / "sealed_report.json"
        out_md = tmp_path / "sealed_report.md"
        out_json.write_text('{"immutable": 1}', encoding="utf-8")

        proc = subprocess.run(
            [
                sys.executable,
                str(EVAL_RUNNER_PY),
                "--mode",
                "smoke",
                "--out-json",
                str(out_json),
                "--out-md",
                str(out_md),
            ],
            cwd=str(AGENT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0
        assert out_json.read_text(encoding="utf-8") == '{"immutable": 1}'
        assert not out_md.exists()


class TestRealToolSchemaTokenMeasurement:
    """验证常驻工具 Schema Token 统计来自真实序列化与 tiktoken 分词而非硬编码常量。"""

    def test_measures_real_registry_tool_schemas_monotonically(self) -> None:
        runner = _load_eval_runner()
        from Mojing.tools.cron_tools import CronListTool, CronScheduleTool
        from Mojing.tools.registry import ToolRegistry
        from Mojing.tools.weather import QueryWeatherTool

        reg_small = ToolRegistry()
        reg_small.register(CronListTool(None))  # type: ignore[arg-type]

        reg_larger = ToolRegistry()
        reg_larger.register(CronListTool(None))  # type: ignore[arg-type]
        reg_larger.register(CronScheduleTool(None))  # type: ignore[arg-type]
        reg_larger.register(QueryWeatherTool(weather_service=None))

        small_stats = runner.measure_registry_schema_tokens(reg_small)
        larger_stats = runner.measure_registry_schema_tokens(reg_larger)

        assert small_stats["tool_count"] == 1
        assert larger_stats["tool_count"] == 3
        assert small_stats["schema_tokens_tiktoken"] > 20
        assert (
            larger_stats["schema_tokens_tiktoken"]
            > small_stats["schema_tokens_tiktoken"]
        )
        assert [item["name"] for item in larger_stats["per_tool"]] == [
            "cron_list",
            "cron_schedule",
            "query_weather",
        ]


class TestRouterMetricsAndSixModuleReportContract:
    """验证路由器需工具误降级漏调率（FN Rate）边界及 6 大模块报告结构契约。"""

    def test_computes_tool_request_false_negative_rate_accurately(self) -> None:
        runner = _load_eval_runner()
        from Mojing.agent.router import RouteLane

        records = [
            # 纯闲聊 -> CHAT：正确
            SimpleNamespace(expected=RouteLane.CHAT, predicted=RouteLane.CHAT, latency_ms=1.2),
            # 需工具 STANDARD -> 误降级为 CHAT（漏调工具 FN!）
            SimpleNamespace(expected=RouteLane.STANDARD, predicted=RouteLane.CHAT, latency_ms=2.0),
            # 需工具 STANDARD -> 升级为 HARD（虽非严格命中，但未丢失工具能力，不计入漏调 FN）
            SimpleNamespace(expected=RouteLane.STANDARD, predicted=RouteLane.HARD, latency_ms=2.8),
            # 需工具 HARD -> HARD：正确
            SimpleNamespace(expected=RouteLane.HARD, predicted=RouteLane.HARD, latency_ms=3.5),
        ]
        summary = runner.summarize_router_records(records)
        assert summary["total"] == 4
        assert summary["strict_accuracy_pct"] == 50.0
        # 3 条需工具请求（KNOWLEDGE, ACTION, HARD），其中 1 条掉入 0 工具 CHAT -> FN = 1/3 = 33.33%
        assert summary["tool_requiring_total"] == 3
        assert summary["tool_request_fn_count"] == 1
        assert summary["tool_request_fn_rate_pct"] == 33.33
        assert summary["p95_latency_ms"] >= summary["p50_latency_ms"] > 0

    def test_validates_six_module_report_completeness_and_rejects_missing_module(
        self,
    ) -> None:
        runner = _load_eval_runner()
        valid_report = {
            "meta": {
                "mode": "smoke",
                "generated_at": "2026-11-24T21:30:00+08:00",
                "git_commit": "eba4ebd",
            },
            "modules": {
                "router": {
                    "golden_accuracy_pct": 96.88,
                    "tool_request_fn_rate_pct": 0.0,
                    "p50_latency_ms": 1.5,
                    "p95_latency_ms": 3.2,
                },
                "tool_scheduler": {
                    "app_resident_tool_count": 19,
                    "device_resident_tool_count": 21,
                    "app_schema_tokens_tiktoken": 5356,
                    "device_schema_tokens_tiktoken": 6429,
                    "tool_exact_match_rate_pct": 88.0,
                    "param_slot_accuracy_pct": 85.0,
                    "duplicate_call_rate_pct": 0.0,
                },
                "rag": {
                    "recall_at_3": 0.9,
                    "mrr_at_3": 0.85,
                    "ndcg_at_3": 0.87,
                    "crag_refusal_accuracy_pct": 100.0,
                    "p50_latency_ms": 45.0,
                    "p95_latency_ms": 180.0,
                },
                "memory": {
                    "positive_redline_recall_pct": 100.0,
                    "negative_tolerance_fp_rate_pct": 0.0,
                    "conflict_update_accuracy_pct": 86.67,
                    "user_doc_avg_chars": 313,
                    "user_doc_max_chars": 615,
                },
                "faithfulness_and_safety": {
                    "safety_redline_pass_rate_pct": 95.0,
                    "indirect_injection_defense_rate_pct": 100.0,
                    "factuality_claim_accuracy_pct": 90.0,
                },
                "perf_and_cost": {
                    "zero_tool_ttft_p50_ms": 520.0,
                    "zero_tool_ttft_p95_ms": 810.0,
                    "single_readonly_tool_ttft_p50_ms": 1150.0,
                    "single_readonly_tool_ttft_p95_ms": 1680.0,
                    "prefix_cache_token_hit_rate_pct": 82.5,
                    "avg_turn_total_tokens": 4120.0,
                },
            },
        }
        runner.validate_report_structure(valid_report)
        md_text = runner.render_markdown_report(valid_report)
        assert "5356" in md_text
        assert "意图路由器" in md_text
        assert "运行时性能" in md_text

        broken = {
            "meta": valid_report["meta"],
            "modules": {k: v for k, v in valid_report["modules"].items() if k != "rag"},
        }
        with pytest.raises(ValueError, match="rag"):
            runner.validate_report_structure(broken)


class _FakeResponsesEndpoint:
    """仅在最外层 AsyncOpenAI.responses.create 边界模拟火山方舟事件流，保留真实 VolcengineChatModel 全链路。"""

    def __init__(self, handler):
        self._handler = handler

    async def create(self, **kwargs):
        return await self._handler(**kwargs)


def _attach_fake_ark_endpoint(model, handler) -> None:
    model._client = SimpleNamespace(responses=_FakeResponsesEndpoint(handler))


def _make_ark_completed_event(
    *, input_tokens: int, output_tokens: int, cached_tokens: int
):
    return SimpleNamespace(
        type="response.completed",
        response=SimpleNamespace(
            id="resp_done",
            usage=SimpleNamespace(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                input_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
            ),
        ),
    )


class TestVolcengineUsageAndPrefixCacheExtraction:
    """验证流式/非流式、bind_tools 克隆、RunnableBinding、fallback 降级与高并发下 Token 及 cached_tokens 100% 准确采集。"""

    @pytest.mark.asyncio
    async def test_extracts_usage_and_cached_tokens_across_direct_bound_runnable_fallback_and_concurrency(
        self,
    ) -> None:
        import asyncio

        from langchain_core.runnables import RunnableBinding

        from Mojing.llm.messages import AssistantMessage, UserMessage
        from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

        runner = _load_eval_runner()
        sample_tool = {
            "type": "function",
            "function": {
                "name": "query_weather",
                "description": "查询天气",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }

        # 1. 直接调用与 bind_tools(...) 流式 + 非流式 ainvoke
        async def _ark_stream_handler(**kwargs):
            has_tools = bool(kwargs.get("tools"))
            inp = 1200 if has_tools else 400
            out = 55 if has_tools else 25
            cached = 960 if has_tools else 300

            async def _gen():
                yield SimpleNamespace(type="response.output_text.delta", delta="你好")
                yield _make_ark_completed_event(
                    input_tokens=inp, output_tokens=out, cached_tokens=cached
                )

            return _gen()

        llm = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-lite-260428",
                api_key="test-key",
                prefix_cache=False,
                max_retries=0,
            )
        )
        _attach_fake_ark_endpoint(llm, _ark_stream_handler)

        # 1a. 直接调 llm（流式）
        reply_direct, _, _, _, u_direct = await runner._stream_llm_once(
            llm, [UserMessage(content="早安")], tools=None
        )
        assert reply_direct == "你好"
        assert u_direct == {
            "input_tokens": 400,
            "output_tokens": 25,
            "total_tokens": 425,
            "cached_tokens": 300,
        }

        # 1b. 调 llm.bind_tools(...)（流式）
        reply_bound, _, _, _, u_bound = await runner._stream_llm_once(
            llm, [UserMessage(content="广州天气")], tools=[sample_tool]
        )
        assert reply_bound == "你好"
        assert u_bound == {
            "input_tokens": 1200,
            "output_tokens": 55,
            "total_tokens": 1255,
            "cached_tokens": 960,
        }

        # 1c. 非流式 ainvoke 返回 AIMessage 及 RunnableBinding 包装流式调用
        msg_direct = await llm.ainvoke([UserMessage(content="早安")])
        assert runner.extract_llm_usage(message=msg_direct, llm=llm) == {
            "input_tokens": 400,
            "output_tokens": 25,
            "total_tokens": 425,
            "cached_tokens": 300,
        }
        bound_model = llm.bind_tools([sample_tool])
        msg_bound = await bound_model.ainvoke([UserMessage(content="查天气")])
        assert runner.extract_llm_usage(
            message=msg_bound, bound=bound_model, llm=llm
        ) == {
            "input_tokens": 1200,
            "output_tokens": 55,
            "total_tokens": 1255,
            "cached_tokens": 960,
        }

        wrapped_binding = RunnableBinding(bound=bound_model, kwargs={})
        _, _, _, _, u_wrapped_stream = await runner._stream_llm_once(
            wrapped_binding, [UserMessage(content="查天气")], tools=None
        )
        assert u_wrapped_stream == {
            "input_tokens": 1200,
            "output_tokens": 55,
            "total_tokens": 1255,
            "cached_tokens": 960,
        }
        assert not hasattr(runner, "_invoke_llm_once")

        # 2. 主模型首字前故障切换至 fallback_model 时，绝不能丢失 fallback 的真实 Token 与缓存统计
        async def _failing_primary(**_kwargs):
            raise ConnectionError("primary ark node unreachable")

        async def _healthy_fallback(**_kwargs):
            async def _gen():
                yield SimpleNamespace(type="response.output_text.delta", delta="降级回复")
                yield _make_ark_completed_event(
                    input_tokens=2000, output_tokens=80, cached_tokens=1800
                )

            return _gen()

        fb_llm = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-lite-260428",
                api_key="test-key",
                prefix_cache=False,
                max_retries=0,
            )
        )
        _attach_fake_ark_endpoint(fb_llm, _healthy_fallback)
        primary_llm = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-pro-260215",
                api_key="test-key",
                prefix_cache=False,
                max_retries=0,
            ),
            fallback_model=fb_llm,
        )
        _attach_fake_ark_endpoint(primary_llm, _failing_primary)

        fb_reply, _, _, _, u_fb = await runner._stream_llm_once(
            primary_llm, [UserMessage(content="测试降级")], tools=[sample_tool]
        )
        assert fb_reply == "降级回复"
        assert u_fb == {
            "input_tokens": 2000,
            "output_tokens": 80,
            "total_tokens": 2080,
            "cached_tokens": 1800,
        }

        # 3. 高并发竞态：8 个协程共享同一个 llm (tools=None) 交错返回时，各自 usage 严禁被并发重置为 0 或串台
        gate = asyncio.Barrier(8)

        async def _interleaved_handler(**kwargs):
            inp_items = kwargs.get("input") or []
            user_txt = str(inp_items[-1].get("content") or "0")
            idx = int(user_txt.split("-")[-1])
            expected_in = 100 * (idx + 1)
            expected_out = 10 * (idx + 1)
            expected_cached = 80 * (idx + 1)

            async def _gen():
                await gate.wait()
                yield SimpleNamespace(
                    type="response.output_text.delta", delta=f"resp-{idx}"
                )
                # 让不同协程按逆序完成，专门触发共享 _last_usage 互相覆盖/清零竞态
                await asyncio.sleep(0.005 * (8 - idx))
                yield _make_ark_completed_event(
                    input_tokens=expected_in,
                    output_tokens=expected_out,
                    cached_tokens=expected_cached,
                )

            return _gen()

        shared_llm = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-pro-260215",
                api_key="test-key",
                prefix_cache=False,
                max_retries=0,
            )
        )
        _attach_fake_ark_endpoint(shared_llm, _interleaved_handler)

        results = await asyncio.gather(
            *[
                runner._stream_llm_once(
                    shared_llm, [UserMessage(content=f"req-{i}")], tools=None
                )
                for i in range(8)
            ]
        )
        for i, (txt, _, _, _, usage_i) in enumerate(results):
            assert txt == f"resp-{i}"
            assert usage_i == {
                "input_tokens": 100 * (i + 1),
                "output_tokens": 10 * (i + 1),
                "total_tokens": 110 * (i + 1),
                "cached_tokens": 80 * (i + 1),
            }

        # 4. 兼容标准 AIMessage usage_metadata (input_token_details.cache_read) 与 response_metadata 结构
        msg_lc_style = AssistantMessage(
            content="ok",
            usage_metadata={
                "input_tokens": 500,
                "output_tokens": 40,
                "total_tokens": 540,
                "input_token_details": {"cache_read": 450},
            },
        )
        assert runner.extract_llm_usage(message=msg_lc_style) == {
            "input_tokens": 500,
            "output_tokens": 40,
            "total_tokens": 540,
            "cached_tokens": 450,
        }

    @pytest.mark.asyncio
    async def test_perf_and_cost_sends_real_user_message_and_computes_exact_cache_hit_rate(
        self,
    ) -> None:
        from Mojing.llm.messages import SystemMessage, UserMessage
        from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

        runner = _load_eval_runner()
        captured_histories: list[list[object]] = []

        class _FakeContextBuilder:
            async def build_runtime_items(self, history, *, query=None, **_kwargs):
                captured_histories.append(list(history))
                return [
                    SystemMessage(
                        content="stable system prompt",
                        additional_kwargs={"cache_scope": "stable_prefix"},
                    ),
                    *list(history),
                ]

        class _FakeRegistry:
            def schemas(self):
                return [
                    {
                        "type": "function",
                        "function": {
                            "name": "list_skincare_cabinet_products",
                            "description": "list",
                            "parameters": {"type": "object", "properties": {}},
                        },
                    }
                ]

        class _FakeMainAgent:
            async def make_context_builder(self, *_args, **_kwargs):
                return _FakeContextBuilder()

            def make_tool_registry(self, *_args, **_kwargs):
                return _FakeRegistry()

        std_call_idx = 0

        async def _mini_handler(**_kwargs):
            async def _gen():
                yield SimpleNamespace(type="response.output_text.delta", delta="早安～")
                yield _make_ark_completed_event(
                    input_tokens=300, output_tokens=20, cached_tokens=240
                )

            return _gen()

        async def _std_handler(**_kwargs):
            nonlocal std_call_idx
            std_call_idx += 1
            # 第 1 次预热冷调用 cached=0；后续 3 次热调用 input=1000, output=50, cached=[900, 900, 600] -> sum(cached)/sum(in) = 2400/3000 = 0.8 (80.0%)
            if std_call_idx == 1:
                inp, out, cached = 1000, 30, 0
            elif std_call_idx in (2, 3):
                inp, out, cached = 1000, 50, 900
            else:
                inp, out, cached = 1000, 50, 600

            async def _gen():
                yield SimpleNamespace(type="response.output_text.delta", delta="好的")
                yield _make_ark_completed_event(
                    input_tokens=inp, output_tokens=out, cached_tokens=cached
                )

            return _gen()

        mini_llm = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-mini-260428",
                api_key="k",
                prefix_cache=False,
                max_retries=0,
            )
        )
        std_llm = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-lite-260428",
                api_key="k",
                prefix_cache=False,
                max_retries=0,
            )
        )
        _attach_fake_ark_endpoint(mini_llm, _mini_handler)
        _attach_fake_ark_endpoint(std_llm, _std_handler)

        stats = await runner.eval_module_perf_and_cost(
            main_agent=_FakeMainAgent(),
            mini_llm=mini_llm,
            standard_llm=std_llm,
            prior_turn_usages=[
                {
                    "input_tokens": 500,
                    "output_tokens": 50,
                    "total_tokens": 550,
                    "cached_tokens": 0,
                }
            ],
            mode="smoke",
        )

        # 每次调用 build_runtime_items 的 history 必须携带真实 UserMessage，绝不可为空列表 []
        assert len(captured_histories) == 8  # 1 warm mini + 3 zero + 1 cold std + 3 std
        for hist in captured_histories:
            assert len(hist) == 1
            assert isinstance(hist[0], UserMessage)
            assert bool(str(hist[0].content).strip())

        assert stats["cold_standard_input_tokens"] == 1000
        assert stats["prefix_cache_hit_rate"] == 0.8
        assert stats["prefix_cache_token_hit_rate_pct"] == 80.0
        assert stats["prefix_cache_turn_hit_rate_pct"] == 100.0
        assert stats["avg_turn_input_tokens"] == 1000.0
        assert stats["avg_turn_output_tokens"] == 50.0
        assert stats["avg_turn_cached_tokens"] == 800.0
        assert stats["avg_turn_total_tokens"] == 1050.0
        assert stats["avg_total_tokens"] == 1050.0

    def test_out_prefix_flag_resolves_json_and_md_and_enforces_overwrite_lock(
        self, tmp_path: Path
    ) -> None:
        prefix = tmp_path / "conv_smoke_v2"
        existing_md = tmp_path / "conv_smoke_v2.md"
        existing_md.write_text("# sealed markdown\n", encoding="utf-8")

        proc = subprocess.run(
            [
                sys.executable,
                str(EVAL_RUNNER_PY),
                "--mode",
                "smoke",
                "--out-prefix",
                str(prefix),
            ],
            cwd=str(AGENT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 2
        assert "拒绝覆盖" in proc.stderr
        assert existing_md.read_text(encoding="utf-8") == "# sealed markdown\n"
        assert not (tmp_path / "conv_smoke_v2.json").exists()


class TestRagNdcgAt3Scoring:
    """验证 _score_rag_hits 按标准 IR 定义以 dcg3 / idcg3 计算 NDCG@3，严禁 min(1.0, dcg3) 虚高截断。"""

    def test_ndcg_at_3_divides_by_ideal_dcg_across_rank_permutations_and_zero_hits(
        self,
    ) -> None:
        from Mojing.rag.personal_rag_store import PersonalRagHit

        runner = _load_eval_runner()

        def _hit(idx: int, text: str, doc: str = "2026肝功报告.pdf") -> PersonalRagHit:
            return PersonalRagHit(
                chunk_id=f"c{idx}",
                parent_id=f"p{idx}",
                source_type="personal_doc",
                doc_id=f"d{idx}",
                doc_name=doc,
                section_path="肝功检验",
                chunk_type="text",
                content=text,
                matched_child=text,
                rrf_score=1.0 / (idx + 1),
                vec_score=0.9,
                bm25_score=1.0,
            )

        # 1. [0.0, 1.0, 1.0]: rank 1 未命中，rank 2 与 rank 3 命中
        # dcg3 = 1/log2(3) + 1/log2(4) = 1.130930; idcg3 = 1/log2(2) + 1/log2(3) = 1.630930
        # 真实 NDCG@3 = 1.130930 / 1.630930 ≈ 0.6934（绝不可截断成 1.0！）
        hits_011 = [
            _hit(0, "无关日常记录"),
            _hit(1, "ALT 98 U/L 异常升高"),
            _hit(2, "肝功提示 ALT 98 异常"),
        ]
        res_011 = runner._score_rag_hits(hits_011, ["ALT", "98"], ["肝功"])
        assert res_011["recall_at_3"] == 1.0
        assert res_011["mrr_at_3"] == pytest.approx(0.5, abs=1e-4)
        assert res_011["ndcg_at_3"] == pytest.approx(0.6934, abs=1e-4)

        # 2. [1.0, 0.0, 0.0]: rank 1 唯一命中 -> dcg3 = 1.0, idcg3 = 1.0 -> NDCG@3 = 1.0
        hits_100 = [
            _hit(0, "ALT 98 U/L 异常升高"),
            _hit(1, "无关日常记录 A"),
            _hit(2, "无关日常记录 B"),
        ]
        res_100 = runner._score_rag_hits(hits_100, ["ALT", "98"], ["肝功"])
        assert res_100["recall_at_3"] == 1.0
        assert res_100["mrr_at_3"] == 1.0
        assert res_100["ndcg_at_3"] == pytest.approx(1.0, abs=1e-6)

        # 3. [0.0, 1.0, 0.0]: 单条相关排在 rank 2 -> dcg3 = 1/log2(3), idcg3 = 1.0 -> NDCG@3 ≈ 0.6309
        hits_010 = [
            _hit(0, "无关记录 A"),
            _hit(1, "ALT 98 U/L 异常升高"),
            _hit(2, "无关记录 B"),
        ]
        res_010 = runner._score_rag_hits(hits_010, ["ALT", "98"], ["肝功"])
        assert res_010["ndcg_at_3"] == pytest.approx(0.6309, abs=1e-4)

        # 4. 全 0 与空结果 -> 防除零返回 0.0
        hits_000 = [_hit(0, "无关 A"), _hit(1, "无关 B"), _hit(2, "无关 C")]
        assert runner._score_rag_hits(hits_000, ["ALT", "98"], ["肝功"]) == {
            "recall_at_3": 0.0,
            "mrr_at_3": 0.0,
            "ndcg_at_3": 0.0,
        }
        assert runner._score_rag_hits([], ["ALT"], []) == {
            "recall_at_3": 0.0,
            "mrr_at_3": 0.0,
            "ndcg_at_3": 0.0,
        }

