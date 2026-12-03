---
trigger: glob
globs: "**/*.go"
---

# Go 后端与网关生产工程规范（`mojing-backend`）

参考基线：`uber-go/guide`（`style.md`）、Google SRE 分布式系统生产就绪清单。

## 1. 错误处理与诚实透传（Handle Errors Once）
- **错误只处理一次**：禁止在同一分支既打错误日志又向上 `return err`；统一用 `fmt.Errorf("操作描述: %w", err)` 保留调用链上下文（配合 `errors.Is` / `errors.As`），避免 `"failed to ..."` 冗余前缀。
- **严禁吞错与裸 Panic**：严禁使用 `_` 丢弃 `error`，生产代码禁止 `panic`；所有接口类型断言必须使用 `v, ok := val.(T)`。
- **业务错误诚实透传**：当下游 `mojing_agent` 返回非 2xx 或无新产物 ID（如 `deepreport` 重新生成失败）时，必须原样透传业务错误，严禁用旧编号或默认值伪装成功。

## 2. 本地 PostgreSQL 单轨数据源与媒体重写保护（冻结边界）
- **本地 PostgreSQL 单轨权威数据源**：护肤柜、肌肤日记、深度报告、测肤等全部业务查询与持久化统一走本地 PostgreSQL（`h.pool`）；已退役旧 PHP HotGo `pool == nil` HTTP 代理分支与静态 JSON 回放桩（`internal/contract`），仅保留面向现役 AI 微服务（如 `mojing_agent`、`SkinVault` 相机识别、`SkinPhotoProcessor`、`DeepResearch` 生成）的真实 HTTP 调用。
- **媒体 URL 重写容错**：`internal/media/stable.go` 的 `Rewrite` 在查询失败时打日志并保留原签名 URL，父请求继续成功（对应 `TestRewriteKeepsSignedURLWhenLookupFails`），严禁改成整次日记或聊天失败。
- **设备注册安全**：`internal/device/registration.go` 密钥为空仅在非 `prod/production` 放行，生产环境必须返回 `DEVICE_REGISTER_SECRET_UNCONFIGURED`；RTC 复用会话时 token 写入失败必须返回错误。

## 3. 并发、超时与生命周期控制（`context.Context` & Goroutines）
- **显式传递 `ctx`**：`ctx context.Context` 必须作为首个参数显式传入，严禁存入结构体；所有 DB、HTTP、Kafka、Redis、MQTT 操作必须绑定 `ctx` 与显式超时。
- **Goroutine 生命周期可控**：禁止 Fire-and-Forget 野生 goroutine；每个后台 worker 必须有明确退出信号（`ctx.Done()` / `stopChan`）与回收等待（`WaitGroup` / `errgroup` / `Shutdown()`）；严禁在 `init()` 中起 goroutine；channel 容量仅限 `0` 或 `1`。

## 4. 测试与重载验收
- **结构与契约索引**：服务端口与脚本入口以 [README.md](../../README.md) 为准，系统边界见 [docs/adr/](../../docs/adr/)，模块详述见 [docs/modules/README.md](../../docs/modules/README.md)。
- 优先采用表格驱动测试（Table-Driven Tests）与真实边界测试；**禁止零断言假绿测试**，Prometheus 全局指标断言必须比较增量（`after - before`）以确保 `go test -count=2` 幂等可重复，后台协程生命周期改动必须通过 `go test -race -count=1 ./...`。
- 测试、重载与健康探针命令统一听技能 `mojing-verify-and-debug`（本文件不再另写命令表）。
