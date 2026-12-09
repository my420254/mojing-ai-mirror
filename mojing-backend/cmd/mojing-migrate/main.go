// Command mojing-migrate applies schema migrations. Run it as a separate
// deploy step (a Kubernetes Job or init container), never from inside the API
// process, so several replicas starting together cannot race on DDL.
//
//	mojing-migrate up       apply all pending migrations
//	mojing-migrate version  print the current version and dirty flag
//	mojing-migrate force N  mark version N as applied (baseline an existing DB,
//	                        or clear a dirty flag after fixing it by hand)
//
// 【架构定位】
// mojing-migrate 是 mojing-backend 的独立数据库 Schema 迁移 CLI 入口（对应 3 端架构中
// mojing-backend 数据层的 DDL 变更工具）。它与 mojing-server、mojing-worker 物理分离，
// 在 K8s 发布流水线中作为前置 Job 或 InitContainer 运行，避免多副本并发启动时同时执行 DDL 引发锁竞争或脏版本状态。
package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/golang-migrate/migrate/v4"
	// 注册 golang-migrate 的 pgx/v5 数据库驱动（向 migrate 全局注册 "pgx5" scheme，供 NewWithSourceInstance 解析）。
	_ "github.com/golang-migrate/migrate/v4/database/pgx/v5"
	"github.com/golang-migrate/migrate/v4/source/iofs"
	"github.com/jackc/pgx/v5"
	"mojing-backend/internal/config"
	"mojing-backend/migrations"
)

// main 是迁移 CLI 的进程入口。
// 将 os.Args[1:] 委托给 run 执行；若出错则打印到标准错误并退出码 1（供 CI/CD 或 K8s Job 感知失败）。
func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "migrate:", err)
		os.Exit(1)
	}
}

// run 解析命令行子命令（up / version / force N），加载数据库配置与内嵌 SQL 迁移文件，并执行对应迁移操作。
// 参数：
//   - args: 去除程序名后的命令行参数切片（即 os.Args[1:]）。
//
// 返回：
//   - error: 参数非法、配置加载失败、驱动初始化失败或迁移执行出错时返回非空错误；
//     注意当 "up" 无待执行迁移（migrate.ErrNoChange）或库处于初始无版本状态（migrate.ErrNilVersion）时视为正常情况返回 nil。
func run(args []string) error {
	// 至少需要一个子命令（up | version | force）。
	if len(args) == 0 {
		return errors.New("usage: migrate up | version | force N")
	}
	// 优先读取环境变量 DATABASE_URL（CI/容器场景常用）；若未设置则回退到 config.LoadDatabase()，
	// 该方法仅解析 Postgres 连接串而不强制校验 HTTP/Redis/Auth 等业务密钥，降低迁移工具的运行依赖。
	databaseURL := os.Getenv("DATABASE_URL")
	if databaseURL == "" {
		cfg, err := config.LoadDatabase()
		if err != nil {
			return err
		}
		databaseURL = cfg.URL
	}
	// 使用 Go embed 嵌入在二进制中的 migrations.FS 创建 iofs 迁移源，避免部署时额外挂载 SQL 目录。
	source, err := iofs.New(migrations.FS, ".")
	if err != nil {
		return err
	}
	// 构造 migrate 实例；需将标准 postgres:// 转换为 pgx/v5 驱动识别的 pgx5:// scheme。
	m, err := migrate.NewWithSourceInstance("iofs", source, pgxURL(databaseURL))
	if err != nil {
		return err
	}
	// 退出前关闭 source 与 database 连接，释放数据库连接与文件句柄。
	defer m.Close()

	switch args[0] {
	case "up":
		// 单点 DDL 自举：全新空库尚未建 agent schema 基础表时，幂等先执行内嵌的 agent_schema_baseline.sql，
		// 确保后续 000001_hotgo_baseline.up.sql 中的 ALTER TABLE agent.* 可一次成功，无需外部脚本双步灌库。
		if err := ensureAgentBaselineIfMissing(databaseURL); err != nil {
			return err
		}
		// 应用所有尚未执行的向上迁移；若已是最新版本（ErrNoChange），属于幂等成功，不报错。
		if err := m.Up(); err != nil && !errors.Is(err, migrate.ErrNoChange) {
			return err
		}
	case "force":
		// 强制将 schema_migrations 表中的 version 标记为指定版本号并清除 dirty 标志。
		// 适用场景：1) 对接已存在表结构的存量库做基线（baseline）；2) 迁移中途失败导致 dirty=true，人工修复 DDL 后解除锁定。
		if len(args) != 2 {
			return errors.New("usage: migrate force N")
		}
		version, err := strconv.Atoi(args[1])
		if err != nil {
			return err
		}
		if err := m.Force(version); err != nil {
			return err
		}
	case "version":
		// 仅查询并打印当前版本，switch 后统一调用 m.Version() 输出。
	default:
		return fmt.Errorf("unknown command %q", args[0])
	}
	// 查询执行后的最新迁移版本及脏状态（dirty=true 表示上次迁移中途中断，需人工介入并用 force 恢复）。
	version, dirty, err := m.Version()
	if errors.Is(err, migrate.ErrNilVersion) {
		fmt.Println("version: none")
		return nil
	}
	if err != nil {
		return err
	}
	fmt.Printf("version: %d dirty: %v\n", version, dirty)
	return nil
}

// The pgx/v5 driver registers the pgx5:// scheme.
// pgxURL 将标准 PostgreSQL 连接串前缀（postgres:// 或 postgresql://）替换为 pgx5://，
// 以匹配 golang-migrate pgx/v5 驱动所注册的 URL Scheme；若已是其他格式则原样返回。
func pgxURL(databaseURL string) string {
	for _, prefix := range []string{"postgres://", "postgresql://"} {
		if rest, ok := strings.CutPrefix(databaseURL, prefix); ok {
			return "pgx5://" + rest
		}
	}
	return databaseURL
}

func ensureAgentBaselineIfMissing(databaseURL string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	conn, err := pgx.Connect(ctx, databaseURL)
	if err != nil {
		return fmt.Errorf("connect for agent baseline check: %w", err)
	}
	defer conn.Close(ctx)
	var reg *string
	if err := conn.QueryRow(ctx, `SELECT to_regclass('agent.agent_messages')::text`).Scan(&reg); err != nil {
		return fmt.Errorf("check agent.agent_messages: %w", err)
	}
	if reg != nil && *reg != "" {
		return nil
	}
	if _, err := conn.Exec(ctx, migrations.AgentBaselineSQL); err != nil {
		return fmt.Errorf("apply embedded agent_schema_baseline.sql: %w", err)
	}
	return nil
}
