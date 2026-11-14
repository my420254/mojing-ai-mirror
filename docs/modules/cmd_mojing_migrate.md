# `cmd/mojing-migrate` 模块文档（独立数据库 Schema 迁移 CLI）

> 对应源码：[main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-migrate/main.go)

---

## 1. 模块职责与架构图

`cmd/mojing-migrate` 是 `mojing-backend` 的独立 PostgreSQL DDL 迁移工具。它在发布流水线中作为前置 Job 或 Kubernetes `InitContainer` 单独运行，与 `mojing-server` / `mojing-worker` 物理隔离，防止多副本并发启动时同时执行 DDL 产生锁竞争或版本脏状态。

```mermaid
flowchart LR
    CliArgs["命令行参数<br/>up / version / force N"] --> RunFunc["run(args)"]
    RunFunc -->|"优先读取"| EnvVar["环境变量 DATABASE_URL"]
    RunFunc -->|"兜底加载"| ConfigDB["config.LoadDatabase()"]
    EmbedFS["migrations.FS<br/>Go embed 内嵌 SQL"] --> IofsSrc["iofs.New(migrations.FS)"]
    EnvVar --> PgxURL["pgxURL() 转换 scheme<br/>postgres:// -> pgx5://"]
    ConfigDB --> PgxURL
    IofsSrc --> MigrateInst["golang-migrate 实例"]
    PgxURL --> MigrateInst
    MigrateInst -->|"执行 DDL / 查写 schema_migrations"| PgDB["PostgreSQL 数据库"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant DeployJob as K8s_Job/运维脚本
    participant MigrateCLI as mojing-migrate
    participant ConfigMod as config.LoadDatabase
    participant MigrateLib as golang-migrate(pgx5)
    participant PostgresDB as PostgreSQL

    DeployJob->>MigrateCLI: 执行 mojing-migrate up
    alt 环境变量 DATABASE_URL 未设置
        MigrateCLI->>ConfigMod: LoadDatabase() 解析 YAML 与环境覆盖
        ConfigMod-->>MigrateCLI: 返回 Postgres DSN
    end
    MigrateCLI->>MigrateCLI: iofs.New(migrations.FS) 读取内嵌 SQL
    MigrateCLI->>MigrateCLI: pgxURL() 将 postgres:// 转为 pgx5://
    MigrateCLI->>MigrateLib: NewWithSourceInstance("iofs", source, url)
    MigrateLib->>PostgresDB: 建立连接并加迁移建议锁
    alt 子命令为 up
        MigrateLib->>PostgresDB: 顺序执行未应用的 *.up.sql
        PostgresDB-->>MigrateLib: 返回执行结果（ErrNoChange 视为成功）
    else 子命令为 force N
        MigrateLib->>PostgresDB: 更新 schema_migrations(version=N, dirty=false)
    end
    MigrateLib->>PostgresDB: 查询 m.Version()
    PostgresDB-->>MigrateCLI: 返回 version 与 dirty 标志
    MigrateCLI-->>DeployJob: 打印版本信息并退出（0 或 1）
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `main` | 入口函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-migrate/main.go#L33-L38) | 调用 `run(os.Args[1:])`，出错写 `stderr` 并以退出码 `1` 终止 |
| `run` | 核心执行函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-migrate/main.go#L47-L110) | 解析 `up/version/force N`，初始化 `iofs` + `pgx5` 迁移器并打印结果 |
| `pgxURL` | 协议转换函数 | [main.go](file:///home/yang/mojing/mojing-backend/cmd/mojing-migrate/main.go#L115-L122) | 将 `postgres://` 或 `postgresql://` 替换为 `golang-migrate` 注册的 `pgx5://` |

---

## 4. 结构体 / 类与字段参数详解

本 CLI 包无导出结构体，核心运行依赖如下：
- **`migrations.FS`**：通过 `embed.FS` 编译期打包全部 SQL 迁移脚本到二进制文件内，部署容器无需额外挂载 SQL 目录。
- **`_ "github.com/golang-migrate/migrate/v4/database/pgx/v5"`**：匿名导入以触发 `init()` 注册 `pgx5` 数据库驱动，复用项目统一的 `pgx/v5` 驱动生态而不引入 `lib/pq`。
- **`args []string`**：支持 `up`（应用全部增量迁移）、`version`（打印当前版本及 `dirty` 状态）、`force N`（人工修复后强制重置版本号并清除 `dirty` 锁）。

---

## 5. 核心函数与方法逐一剖析

1. **`run(args []string) error`** ([L47-L110](file:///home/yang/mojing/mojing-backend/cmd/mojing-migrate/main.go#L47-L110))
   - **配置解耦**：优先读 `os.Getenv("DATABASE_URL")`，若为空再调 `config.LoadDatabase()`，避免像 `config.Load()` 那样强制校验微信小程序密钥、Agent Token 等与数据库无关的环境变量。
   - **幂等容错**：`m.Up()` 返回 `migrate.ErrNoChange` 时不报错；`m.Version()` 返回 `migrate.ErrNilVersion` 时打印 `version: none` 并返回 `nil`。
   - **资源释放**：`defer m.Close()` 确保无论成功与否均关闭数据库物理连接和 `iofs` 句柄。
2. **`pgxURL(databaseURL string) string`** ([L115-L122](file:///home/yang/mojing/mojing-backend/cmd/mojing-migrate/main.go#L115-L122))
   - 使用 `strings.CutPrefix` 替换前缀，保留后半段主机、端口、库名及查询参数（如 `sslmode=disable`）。

---

## 6. 设计原则与架构思路

- **DDL 与应用进程解耦**：将迁移逻辑剥离出 `mojing-server`，由编排层保证“先单实例迁移、再滚动启动多副本服务”，是云原生微服务高可用部署的标准实践。
- **单文件零外部依赖分发**：利用 `go:embed` 把 SQL 脚本打进可执行文件，消除镜像打包遗漏脚本或路径漂移风险。

---

## 7. 生产防坑指南

1. **禁止多实例并发迁移**：切勿把 `m.Up()` 写回 `mojing-server` 的 `main()` 中，否则多 Pod 同时上线时轻则锁等待超时，重则把库卡在 `dirty=true`。
2. **`dirty=true` 恢复流程**：若某条迁移 SQL 执行半途报错导致库被锁在 `dirty` 状态，必须先人工核实数据库半成品 DDL 并回滚/补全，再执行 `mojing-migrate force <上一正常版本号>` 解锁，切忌直接对脏版本反复重试。

---

## 8. 高频面试八股关联

- **PostgreSQL Advisory Lock（咨询锁）**：`golang-migrate` 底层通过 Postgres `pg_advisory_lock` 实现迁移期间的互斥锁，防止并发执行破坏 `schema_migrations`。
- **幂等部署与前向兼容（Expand-and-Contract）**：零停机发布时，新迁移应只做向后兼容变更（如先加可空列），待旧版本服务全部下线后再清理旧列。
