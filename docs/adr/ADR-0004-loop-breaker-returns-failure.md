# ADR-0004: 工具重复调用熔断与拦截回执必须返回 ok=False

- **Status**: Accepted
- **Date**: 2026-11-18

## Context
`_execute_pending_tools` 在连续重复调用同一工具参数指纹到第 3 次时会触发循环熔断（`repeated_tool_call_loop_breaker`）。若拦截回执返回 `"ok": True`，上游无法区分真实执行成功与被动熔断。

## Decision
循环熔断器及所有被门禁阻止/失败的工具回执，必须返回结构化 `"ok": False`（附带 `reason` / `error_code` / `action`），供图执行器与未来 `verify_turn_factuality` 直接基于结构化字段判定工具未成功。

## Consequences
- 优点：输出真实性校验无需依赖模糊关键词猜测工具成功与否。
- 代价：下游解析工具结果时须把 `"ok": False` 视作明确未完成事实。

## Confirmation
- 熔断回执锁定单测：`tests/agent/test_parallel_tools.py`（`test_third_identical_call_is_not_ok` 断言 `blocked["ok"]` 为 `False` 且 `blocked["reason"] == "repeated_tool_call_loop_breaker"`）。
