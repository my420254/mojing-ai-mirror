package platform

import (
	"context"
	"time"

	"github.com/redis/go-redis/v9"
	"mojing-backend/internal/config"
)

// NewRedis creates the single process-wide client. go-redis keeps its own
// connection pool; callers must not create clients per request.
// NewRedis 创建整个进程共享的 go-redis 客户端实例（内部自带并发安全的连接池）：
// 显式设置 DialTimeout / ReadTimeout / WriteTimeout 均为 2 秒防止 Redis 抖动拖垮上游请求协程，
// 并在启动时执行 3 秒超时的 Ping 校验（Fail-Fast），失败则关闭客户端释放资源。
func NewRedis(ctx context.Context, cfg config.Redis) (*redis.Client, error) {
	client := redis.NewClient(&redis.Options{
		Addr:         cfg.Addr,
		Password:     cfg.Password,
		DB:           cfg.DB,
		DialTimeout:  2 * time.Second,
		ReadTimeout:  2 * time.Second,
		WriteTimeout: 2 * time.Second,
	})
	pingCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	if err := client.Ping(pingCtx).Err(); err != nil {
		_ = client.Close()
		return nil, err
	}
	return client, nil
}
