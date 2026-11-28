# Ticket 04: 生产级无状态 Dockerfile、三端双层 GitHub Actions 流水线与小程序 `miniprogram-ci`

Status: resolved
Depends-On: issues/03-production-trace-replay-and-langfuse-flywheel-cli.md
Spec: `/home/yang/mojing/.scratch/adr-0010-production-ci-cd-and-stateless-agentops/spec.md`

## 一、目标与边界

修复损坏的 Docker 构建配置，落地大厂标准的“PR 秒级快门禁 + 主干/发版真模型评测门禁”双层 GitHub Actions 流水线，并补齐微信小程序 `miniprogram-ci` 命令行自动上传体验版脚本。

## 二、TDD 实施步骤（先写基础设施契约校验单测 `tests/infra/test_ci_and_docker_contracts.py`，再写实现）

### 1. 先写契约红灯单测（`mojing_agent/tests/infra/test_ci_and_docker_contracts.py`）
断言以下真实文件契约：
- `mojing_agent/Dockerfile` 中所有 `COPY <src> <dst>` 的本地源路径在仓库中 100% 物理存在（不再出现 `simpleclaw`、`admin`），不包含 `redis-server` 安装，包含非 root `USER` 与 `/healthz` 探针；
- `mojing_agent/entrypoint.sh` 不包含 `redis-server --daemonize`，包含 `--timeout-graceful-shutdown`；
- `mojing-backend/Dockerfile` 存在且采用多阶段构建编译 `./cmd/mojing-server` 与 `./cmd/mojing-worker`；
- Monorepo 根 `.github/workflows/*.yml`（`ci.yml` 与 `eval-gate.yml`）均可被 `yaml.safe_load` 解析，且：
  - `/home/yang/mojing/.github/workflows/ci.yml` 包含三端按路径隔离的 Job：
    - `agent-ci`：含 `eval/golden/` 只读校验、`verify_regression_append_only`、`run_arch_watchdog.sh`、`pytest` 与 `docker build`；
    - `backend-ci`：含 `go vet`、`go test -race` 与 `docker build`；
    - `miniprogram-ci`：含 `npm run typecheck`、`npm run test:realtime`、`npm run build`；
  - `/home/yang/mojing/.github/workflows/eval-gate.yml` 包含 `run_convergence_eval.py`、`calibrate_judge.py` 与 `release_gate.py`。

### 2. 修复与补齐生产级容器配置
- **`mojing_agent/Dockerfile` & `entrypoint.sh` & `docker-compose.yml`**：
  - 基础镜像使用 `python:3.12-slim`（兼容全部锁定的 wheel 依赖），仅安装 `curl ca-certificates`，创建非 root 用户 `appuser`；
  - 仅 `COPY` 真实存在的运行必需目录（`requirements.txt`、`Mojing`、`script`、`entrypoint.sh`）；
  - `entrypoint.sh`：移除内置 `redis-server` 启动逻辑；若设置了 `REDIS_URL` 且未设 `RUNTIME_TASK_REDIS_URL` 则自动映射，启动 `uvicorn Mojing.api.server:app --host 0.0.0.0 --port 8000 --workers "${UVICORN_WORKERS:-2}" --timeout-graceful-shutdown "${MOJING_SHUTDOWN_DRAIN_SECONDS:-20}" --log-level "${LOG_LEVEL:-info}"`；
  - `Dockerfile` 与 `docker-compose.yml` 的 `HEALTHCHECK` 统一改为 `http://127.0.0.1:8000/healthz`，镜像名由旧 `simpleclaw-agent` 更新为 `mojing-agent:${TAG:-latest}`。
- **新建 `mojing-backend/Dockerfile`**：
  - Stage 1（`golang:1.24-alpine`）：利用 `go.mod` / `go.sum` 缓存层，`CGO_ENABLED=0` 编译 `/out/mojing-server`（`./cmd/mojing-server`）与 `/out/mojing-worker`（`./cmd/mojing-worker`）；
  - Stage 2（`alpine:3.20`）：安装 `ca-certificates tzdata wget`，拷贝二进制与 `config/`，切换非 root `USER appuser`，默认 `EXPOSE 8011` 与 `ENTRYPOINT ["/app/mojing-server"]`。

### 3. Monorepo 双层 GitHub Actions 流水线与小程序 `miniprogram-ci`
- **`/home/yang/mojing/.github/workflows/ci.yml`**（`push` 与 `pull_request` 触发）：
  - 使用 `dorny/paths-filter`（或分路径过滤）按改动目录并行触发对应 Job，避免改小程序时重跑 Python/Go：
    - `agent-ci`（`mojing_agent/**` 或 `.github/workflows/**`）：挂载 `pgvector/pgvector:pg16` 与 `redis:7-alpine` 服务容器，依次执行防篡改门禁（`git diff --exit-code -- mojing_agent/eval/golden/ mojing_agent/eval/reports/` + `verify_regression_append_only`）$\rightarrow$ `compileall` & `run_arch_watchdog.sh` $\rightarrow$ `pytest tests/ -q` $\rightarrow$ `docker build ./mojing_agent`；
    - `backend-ci`（`mojing-backend/**` 或 `.github/workflows/**`）：执行 `go vet ./...`、`go test -race -count=1 ./...` 与 `docker build ./mojing-backend`；
    - `miniprogram-ci`（`MagicMirrorFrontEndV2/**` 或 `.github/workflows/**`）：执行 `npm ci`、`npm run typecheck`、`npm run test:realtime`、`npm run build`，并在 `github.ref == 'refs/heads/main'` 且配置了 `secrets.WECHAT_CI_PRIVATE_KEY` 时自动上传微信体验版。
- **`/home/yang/mojing/.github/workflows/eval-gate.yml`**：在 `workflow_dispatch` 及 `push` 到 `main` / `tags: ['v*']` 触发，注入受保护模型密钥在 `mojing_agent` 目录运行 `regression` 回归集、`calibrate_judge.py --min-kappa 0.80` 与 `release_gate.py`。
- **`MagicMirrorFrontEndV2/scripts/upload-ci.cjs` 与 `package.json`**：
  - 编写 `scripts/upload-ci.cjs`：读取 `WECHAT_APPID`（或 `project.config.json` 的 `appid`，但拒绝测试号占位符除非显式指定）、`WECHAT_CI_PRIVATE_KEY`（私钥内容或 `WECHAT_CI_PRIVATE_KEY_PATH`）、`GITHUB_SHA` 作为版本号，调用 `miniprogram-ci` 的 `ci.upload({ project, version, desc, setting: { es6: true, minify: true } })` 上传 `dist/` 产物；缺失私钥环境变量时向 `stderr` 输出明确错误并 `process.exit(1)`；
  - 在 `package.json` 的 `scripts` 新增 `"upload:ci": "node scripts/upload-ci.cjs"`。

## 三、验收标准

1. `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/infra/test_ci_and_docker_contracts.py -q` 通过。
2. `cd /home/yang/mojing/MagicMirrorFrontEndV2 && npm run typecheck && npm run test:realtime && npm run build` 通过，且未配置密钥时 `node scripts/upload-ci.cjs` 返回退出码 `1` 并打印清晰缺失变量提示。
