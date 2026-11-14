package platform

import (
	"context"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/config"
)

// NewPostgres opens one pool for the whole process. Handlers receive it by
// injection; nothing else should open connections.
// NewPostgres 为整个进程创建唯一共享的 pgxpool.Pool 连接池：
// 1. 解析 DSN 并设置连接池生命周期参数（MaxConns、MaxConnLifetime=1h、MaxConnIdleTime=30m、HealthCheckPeriod=1m）；
// 2. 启动期立即执行一次带 3 秒超时的 Ping 探活（Fail-Fast），若失败则释放池并返回错误，防止进程带病启动。
func NewPostgres(ctx context.Context, cfg config.Postgres) (*pgxpool.Pool, error) {
	poolCfg, err := pgxpool.ParseConfig(cfg.URL)
	if err != nil {
		return nil, err
	}
	// 限制最大并发物理连接数（默认 8），防止多副本叠加超出 Postgres max_connections。
	poolCfg.MaxConns = cfg.MaxConns
	// 连接最长存活 1 小时，配合平滑轮换，避免长期连接在云数据库主从切换/服务端内存膨胀后失效。
	poolCfg.MaxConnLifetime = time.Hour
	// 空闲连接超过 30 分钟自动回收，节约 DB 连接槽位。
	poolCfg.MaxConnIdleTime = 30 * time.Minute
	// 后台每 1 分钟对空闲连接做一次健康探活，提前剔除已被防火墙/中间件静默断开的半开连接。
	poolCfg.HealthCheckPeriod = time.Minute
	pool, err := pgxpool.NewWithConfig(ctx, poolCfg)
	if err != nil {
		return nil, err
	}
	// 启动时 Fail-Fast 连通性校验：3 秒超时，失败时显式 Close 避免连接泄漏。
	pingCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	if err := pool.Ping(pingCtx); err != nil {
		pool.Close()
		return nil, err
	}
	return pool, nil
}

// InTx commits when fn returns nil and rolls back otherwise, including on panic.
// InTx 封装数据库事务模板：委托给 pgx.BeginFunc 执行，fn 返回 nil 自动 Commit，
// 返回非 nil 错误或发生 panic 时自动执行 Rollback（panic 会继续向上传播）。
func InTx(ctx context.Context, pool *pgxpool.Pool, fn func(pgx.Tx) error) error {
	return pgx.BeginFunc(ctx, pool, fn)
}
