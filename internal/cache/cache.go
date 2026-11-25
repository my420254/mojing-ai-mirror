// Package cache provides Redis cache-aside storage with singleflight stampede
// protection, null-sentinel penetration defense, TTL jitter against cache
// avalanches, and distributed locking via bsm/redislock.
//
// 【架构定位】
// cache 是 mojing-backend 的高并发缓存与分布式锁基础设施（目前主要服务于 auth 与 device 模块）：
//  1. Cache-Aside 泛型读取（GetOrLoadJSON[T]）：集成防缓存击穿（singleflight 请求合并 + 组内二次回查）、
//     防缓存穿透（空值哨兵 nullSentinel 30s+5s 抖动缓存）、防缓存雪崩（随机 TTL 抖动 jitteredTTL）；
//  2. 缓存键空间隔离（NamespaceFromDSN）：根据 Postgres DSN 的 host+path 哈希生成 8 位十六进制前缀，
//     确保共用同一 Redis 的多个环境或测试库之间缓存不串味；
//  3. 批量异步/流水线失效（Delete）：多键失效时使用 Redis Pipeline 合并网络 RTT；
//  4. 分布式短锁（ObtainLock）：基于 bsm/redislock，并在 Redis 异常时自动降级（fallback），交由数据库锁兜底。
package cache

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"net/url"
	"slices"
	"strings"
	"time"

	"github.com/bsm/redislock"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/redis/go-redis/v9"
	"golang.org/x/sync/singleflight"
)

// nullSentinel 是写入 Redis 的空值哨兵标记，用于拦截针对不存在资源的恶意查询（缓存穿透）。
const nullSentinel = "__MOJING_NULL__"

var (
	// cacheRequests 按缓存业务名（cache）与命中结果（hit/null_hit/miss/corrupt/error/bypass/set_error）打点。
	cacheRequests = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_cache_requests_total",
		Help: "Redis cache-aside outcomes partitioned by cache name and result.",
	}, []string{"cache", "outcome"})

	// distributedLocks 按锁名（lock）与获取结果（acquired/contended/fallback）打点。
	distributedLocks = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "mojing_distributed_locks_total",
		Help: "Distributed lock acquisition outcomes partitioned by lock name.",
	}, []string{"lock", "outcome"})

	// ErrLockContended reports that another worker holds the distributed lock.
	// ErrLockContended 表示分布式锁当前被其他并发协程/实例持有（重试耗尽仍未抢到）。
	ErrLockContended = errors.New("distributed lock contended")
)

// Store 封装基于 Redis 的命名空间缓存存储、Singleflight 合并组与分布式锁客户端。
type Store struct {
	// rdb 为共享 Redis 客户端；为 nil 时 Store 处于旁路模式，直接透传回源。
	rdb *redis.Client
	// locker 为基于 redislock 的分布式锁客户端。
	locker *redislock.Client
	// prefix 为格式化后的全量键前缀，形如 "mojing:<ns>:"。
	prefix string
	// nullTTL 为空值哨兵的基础 TTL（默认 30s）。
	nullTTL time.Duration
	// group 为 golang.org/x/sync/singleflight 分组，对同进程内针对同一 fullKey 的并发回源请求合并为单次 DB 查询。
	group singleflight.Group
	// ioTimeout 为单次 Redis 读写/释放锁的硬超时（默认 1500ms），避免 Redis 阻塞拖垮业务请求。
	ioTimeout time.Duration
}

// NamespaceFromDSN derives a deterministic short namespace prefix from a Postgres
// DSN so deployments sharing one DB share Redis cache keys while isolated test
// databases do not collide.
// NamespaceFromDSN 根据 Postgres DSN 派生确定性的 8 位短十六进制命名空间（SHA-256 前 4 字节）：
// 仅对 url.Parse 后的 Host + Path（即库地址与库名）做哈希，忽略账号密码或 sslmode 参数差异，
// 既保证连接同一数据库的多副本共享缓存，又防止隔离的测试数据库互相污染缓存键。
func NamespaceFromDSN(dsn string) string {
	trimmed := strings.TrimSpace(dsn)
	if trimmed == "" {
		return "default"
	}
	u, err := url.Parse(trimmed)
	keyInput := trimmed
	if err == nil && (u.Host != "" || u.Path != "") {
		keyInput = u.Host + u.Path
	}
	sum := sha256.Sum256([]byte(keyInput))
	return hex.EncodeToString(sum[:4])
}

// New 构造 Cache Store 实例：
// - namespace 为空时退回 "default"，并固定拼装前缀 "mojing:<ns>:"；
// - 默认空值缓存 TTL 为 30s，单次 Redis IO 超时为 1500ms。
func New(rdb *redis.Client, namespace string) *Store {
	ns := strings.Trim(strings.TrimSpace(namespace), ":")
	if ns == "" {
		ns = "default"
	}
	var locker *redislock.Client
	if rdb != nil {
		locker = redislock.New(rdb)
	}
	return &Store{
		rdb:       rdb,
		locker:    locker,
		prefix:    "mojing:" + ns + ":",
		nullTTL:   30 * time.Second,
		ioTimeout: 1500 * time.Millisecond,
	}
}

// Enabled 报告缓存客户端是否已配置就绪。
func (s *Store) Enabled() bool { return s != nil && s.rdb != nil }

// Client 返回底层 *redis.Client（s 为 nil 时安全返回 nil）。
func (s *Store) Client() *redis.Client {
	if s == nil {
		return nil
	}
	return s.rdb
}

// Key 将若干逻辑片段清洗（裁剪空白与多余冒号）后拼接到命名空间前缀之后，生成最终 Redis 物理 Key。
func (s *Store) Key(parts ...string) string {
	cleaned := make([]string, 0, len(parts))
	for _, p := range parts {
		if trimmed := strings.Trim(strings.TrimSpace(p), ":"); trimmed != "" {
			cleaned = append(cleaned, trimmed)
		}
	}
	return s.prefix + strings.Join(cleaned, ":")
}

// Delete removes one or more logical keys (relative to namespace prefix) using a
// single Redis pipeline round-trip when multiple keys are invalidated together.
// Delete 删除一个或多个相对逻辑键（常在 DB 写操作后主动失效缓存）：
// - 使用 context.WithoutCancel(ctx) + s.ioTimeout 确保即使前端断开连接，缓存失效依然尽量完成，防止脏缓存残留；
// - 单键直接 DEL，多键自动切换为 Pipeline 打包一次 RTT 提交，降低网络往返耗时。
func (s *Store) Delete(ctx context.Context, keys ...string) {
	if !s.Enabled() || len(keys) == 0 {
		return
	}
	fullKeys := make([]string, 0, len(keys))
	for _, k := range keys {
		if k != "" {
			fullKeys = append(fullKeys, s.Key(k))
		}
	}
	if len(fullKeys) == 0 {
		return
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), s.ioTimeout)
	defer cancel()
	if len(fullKeys) == 1 {
		if err := s.rdb.Del(rctx, fullKeys[0]).Err(); err != nil && !errors.Is(err, redis.Nil) {
			slog.Default().WarnContext(rctx, "redis cache delete failed", "key", fullKeys[0], "err", err)
		}
		return
	}
	pipe := s.rdb.Pipeline()
	for _, fk := range fullKeys {
		pipe.Del(rctx, fk)
	}
	if _, err := pipe.Exec(rctx); err != nil && !errors.Is(err, redis.Nil) {
		slog.Default().WarnContext(rctx, "redis cache pipeline delete failed", "count", len(fullKeys), "err", err)
	}
}

// DeleteErr 同步删除指定逻辑缓存键并将底层 Redis 异常向上返回（供隐私注销等强一致链路使用，遵循 Handle Errors Once）。
func (s *Store) DeleteErr(ctx context.Context, keys ...string) (int, error) {
	if !s.Enabled() || len(keys) == 0 {
		return 0, nil
	}
	fullKeys := make([]string, 0, len(keys))
	for _, k := range keys {
		if k != "" {
			fullKeys = append(fullKeys, s.Key(k))
		}
	}
	if len(fullKeys) == 0 {
		return 0, nil
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), s.ioTimeout)
	defer cancel()
	n, err := s.rdb.Del(rctx, fullKeys...).Result()
	if err != nil && !errors.Is(err, redis.Nil) {
		return 0, fmt.Errorf("redis delete keys: %w", err)
	}
	return int(n), nil
}

// DeleteRawKeys 直接按完整物理 Redis 键名批量删除（用于与 Python 侧共享的跨端缓存键精准淘汰）。
func (s *Store) DeleteRawKeys(ctx context.Context, rawKeys ...string) error {
	if !s.Enabled() || len(rawKeys) == 0 {
		return nil
	}
	clean := make([]string, 0, len(rawKeys))
	for _, k := range rawKeys {
		if k != "" {
			clean = append(clean, k)
		}
	}
	if len(clean) == 0 {
		return nil
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), s.ioTimeout)
	defer cancel()
	if err := s.rdb.Del(rctx, clean...).Err(); err != nil && !errors.Is(err, redis.Nil) {
		return fmt.Errorf("redis delete raw keys: %w", err)
	}
	return nil
}

func escapeRedisGlob(raw string) string {
	var b strings.Builder
	b.Grow(len(raw))
	for i := 0; i < len(raw); i++ {
		switch raw[i] {
		case '\\', '*', '?', '[', ']':
			b.WriteByte('\\')
		}
		b.WriteByte(raw[i])
	}
	return b.String()
}

func hasExactColonSegment(logicalKey, target string) bool {
	if logicalKey == "" || target == "" {
		return false
	}
	return slices.Contains(strings.Split(logicalKey, ":"), target)
}

// PurgeUserKeys 仅在本 Store 命名空间前缀（及对应限流前缀）下，按精确冒号段边界扫描并删除目标用户缓存键（G-SEC-03）：
//   - 转义全部 Redis glob 通配符，并二次核对冒号分段精确相等，杜绝 `user_1` 误删 `user_10` 或跨库命名空间误删；
//   - 遇到 Scan / Del 错误原样返回 error（不在此处打重复日志，遵循 Handle Errors Once）。
func (s *Store) PurgeUserKeys(ctx context.Context, userID string) (int, error) {
	clean := strings.TrimSpace(userID)
	if !s.Enabled() || clean == "" {
		return 0, nil
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer cancel()

	escaped := escapeRedisGlob(clean)
	prefixes := []string{s.prefix}
	if strings.HasPrefix(s.prefix, "mojing:") {
		prefixes = append(prefixes, "mojing:rl:"+strings.TrimPrefix(s.prefix, "mojing:"))
	}

	seen := make(map[string]struct{})
	for _, pfx := range prefixes {
		patterns := []string{
			pfx + escaped,
			pfx + escaped + ":*",
			pfx + "*:" + escaped,
			pfx + "*:" + escaped + ":*",
		}
		for _, match := range patterns {
			var cursor uint64
			for {
				keys, next, err := s.rdb.Scan(rctx, cursor, match, 200).Result()
				if err != nil {
					return 0, fmt.Errorf("redis scan user keys (%s): %w", pfx, err)
				}
				for _, k := range keys {
					if !strings.HasPrefix(k, pfx) {
						continue
					}
					logical := strings.TrimPrefix(k, pfx)
					if hasExactColonSegment(logical, clean) {
						seen[k] = struct{}{}
					}
				}
				cursor = next
				if cursor == 0 {
					break
				}
			}
		}
	}
	if len(seen) == 0 {
		return 0, nil
	}
	toDelete := make([]string, 0, len(seen))
	for k := range seen {
		toDelete = append(toDelete, k)
	}
	total := 0
	for start := 0; start < len(toDelete); start += 200 {
		end := min(start+200, len(toDelete))
		n, err := s.rdb.Del(rctx, toDelete[start:end]...).Result()
		if err != nil && !errors.Is(err, redis.Nil) {
			return total, fmt.Errorf("redis del user keys: %w", err)
		}
		total += int(n)
	}
	return total, nil
}

// ObtainLock acquires a short-lived Redis distributed lock with bounded retries.
// When Redis is unavailable or unconfigured, it records fallback and returns a
// no-op releaser with err=nil so callers can degrade safely to DB locks.
// ObtainLock 获取有界重试的 Redis 分布式短锁：
// - 重试策略：LinearBackoff(20ms) 最多重试 15 次（约 300ms 窗口），避免请求无限自旋；
// - 返回值 (release, acquired, err)：
//  1. 获取成功：返回真实解锁闭包（使用独立 Background+ioTimeout 确保必然尝试释放）、acquired=true、err=nil；
//  2. 锁被其他节点占用（ErrNotObtained）：返回 nil、acquired=false、ErrLockContended；
//  3. Redis 未配置或发生网络错误：触发安全降级（fallback），返回空操作闭包 func(){}、acquired=false、err=nil，
//     交由下游数据库事务行锁（SELECT FOR UPDATE）继续兜底保证正确性。
func (s *Store) ObtainLock(ctx context.Context, lockName, resourceKey string, ttl time.Duration) (func(), bool, error) {
	if s == nil || s.locker == nil {
		distributedLocks.WithLabelValues(lockName, "fallback").Inc()
		return func() {}, false, nil
	}
	if ttl <= 0 {
		ttl = 5 * time.Second
	}
	lockKey := s.Key("lock", lockName, resourceKey)
	lock, err := s.locker.Obtain(ctx, lockKey, ttl, &redislock.Options{
		RetryStrategy: redislock.LimitRetry(redislock.LinearBackoff(20*time.Millisecond), 15),
	})
	if errors.Is(err, redislock.ErrNotObtained) {
		distributedLocks.WithLabelValues(lockName, "contended").Inc()
		return nil, false, ErrLockContended
	}
	if err != nil {
		distributedLocks.WithLabelValues(lockName, "fallback").Inc()
		slog.Default().WarnContext(ctx, "redis distributed lock unavailable, falling back", "lock", lockName, "err", err)
		return func() {}, false, nil
	}
	distributedLocks.WithLabelValues(lockName, "acquired").Inc()
	return func() {
		rctx, cancel := context.WithTimeout(context.Background(), s.ioTimeout)
		defer cancel()
		_ = lock.Release(rctx)
	}, true, nil
}

// GetOrLoadJSON implements cache-aside over Redis with singleflight stampede
// coalescing, null-sentinel penetration defense, TTL jitter against avalanches,
// and fail-open degradation to the loader when Redis fails.
// GetOrLoadJSON 实现泛型化的 Cache-Aside（旁路缓存）查询模板：
// 参数：
//   - ctx: 上游请求上下文；
//   - s: Cache Store（为 nil 时自动旁路直连 loader）；
//   - cacheName: Prometheus 指标标签名；
//   - key: 逻辑缓存键；
//   - ttl / jitter: 基础过期时间与随机抖动上限（防大量热点键同时过期引发缓存雪崩）；
//   - loader: 缓存未命中时的回源函数（通常查 Postgres）；
//   - isNotFound / notFoundErr: 识别“记录不存在”业务错误的判定与构造函数，用于缓存空值哨兵防穿透。
//
// 核心防护链路：
//  1. 首次查 Redis：命中 JSON 直接反序列化返回；命中 nullSentinel 返回 notFoundErr；JSON 损坏计为 corrupt 继续回源覆盖；
//  2. 进入 singleflight.Do：合并同一进程内并发 miss 请求，内部使用 context.WithoutCancel(ctx)+10s 超时，
//     避免领头协程因单个客户端断连被取消导致整批等待者失败；
//  3. singleflight 内部 Double-Check：再次查询 Redis，防止在排队等待锁期间前一个 flight 已回填好缓存；
//  4. 执行 loader 回源：若返回 NotFound 则写入带 5s 随机抖动的 nullSentinel（30s~35s）；成功则序列化后写入 Redis（ttl+jitter）。
func GetOrLoadJSON[T any](
	ctx context.Context,
	s *Store,
	cacheName string,
	key string,
	ttl time.Duration,
	jitter time.Duration,
	loader func(context.Context) (T, error),
	isNotFound func(error) bool,
	notFoundErr func() error,
) (T, error) {
	var zero T
	if s == nil {
		cacheRequests.WithLabelValues(cacheName, "bypass").Inc()
		return loader(ctx)
	}
	fullKey := s.Key(key)
	// 第一阶段：无锁快速读取 Redis。
	if s.rdb != nil {
		raw, err := s.getString(ctx, fullKey)
		switch {
		case err == nil:
			if raw == nullSentinel {
				cacheRequests.WithLabelValues(cacheName, "null_hit").Inc()
				if notFoundErr != nil {
					return zero, notFoundErr()
				}
				return zero, errors.New("cached not found")
			}
			var decoded T
			if uErr := json.Unmarshal([]byte(raw), &decoded); uErr == nil {
				cacheRequests.WithLabelValues(cacheName, "hit").Inc()
				return decoded, nil
			}
			// 缓存数据反序列化失败（例如版本升级结构体字段不兼容），打点后走回源重建。
			cacheRequests.WithLabelValues(cacheName, "corrupt").Inc()
		case errors.Is(err, redis.Nil):
			cacheRequests.WithLabelValues(cacheName, "miss").Inc()
		default:
			// Redis 网络/超时错误不阻断业务，记录 error 指标后继续走回源。
			cacheRequests.WithLabelValues(cacheName, "error").Inc()
		}
	} else {
		cacheRequests.WithLabelValues(cacheName, "bypass").Inc()
	}

	// 第二阶段：使用 singleflight 合并同进程内针对 fullKey 的并发回源（防缓存击穿/惊群）。
	val, err, _ := s.group.Do(fullKey, func() (any, error) {
		// 使用 WithoutCancel 剥离首个请求取消信号并限定 10s 回源上限，保护同飞的其余等待协程。
		sfCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
		defer cancel()

		// Double-check cache inside singleflight in case an earlier flight just populated it.
		// 组内二次校验缓存，避免刚结束的上一批 flight 刚刚写完缓存时重复查询数据库。
		if s.rdb != nil {
			if raw, gErr := s.getString(sfCtx, fullKey); gErr == nil {
				if raw == nullSentinel {
					if notFoundErr != nil {
						return zero, notFoundErr()
					}
					return zero, errors.New("cached not found")
				}
				var decoded T
				if uErr := json.Unmarshal([]byte(raw), &decoded); uErr == nil {
					return decoded, nil
				}
			}
		}

		// 执行回源加载函数。
		loaded, lErr := loader(sfCtx)
		if lErr != nil {
			// 若回源明确报告“不存在”，写入空值哨兵防止恶意不存在 Key 穿透打挂数据库。
			if s.rdb != nil && isNotFound != nil && isNotFound(lErr) {
				s.setString(sfCtx, fullKey, nullSentinel, jitteredTTL(s.nullTTL, 5*time.Second))
			}
			return zero, lErr
		}
		// 回源成功，序列化为 JSON 并附带随机 jitter 写回 Redis。
		if s.rdb != nil {
			if encoded, mErr := json.Marshal(loaded); mErr == nil {
				s.setString(sfCtx, fullKey, string(encoded), jitteredTTL(ttl, jitter))
			}
		}
		return loaded, nil
	})
	if err != nil {
		return zero, err
	}
	typed, ok := val.(T)
	if !ok {
		// 防御性类型断言兜底：理论上不会发生，异常时直接回源保证正确性。
		return loader(ctx)
	}
	return typed, nil
}

// getString 在独立 ioTimeout（1500ms）保护下读取 Redis 字符串值，避免单次 Redis 卡顿阻塞业务协程。
func (s *Store) getString(ctx context.Context, fullKey string) (string, error) {
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), s.ioTimeout)
	defer cancel()
	return s.rdb.Get(rctx, fullKey).Result()
}

// setString 在独立 ioTimeout 保护下回填 Redis 缓存（ttl<=0 时跳过写入）；写入失败静默打点而不影响主流程返回。
func (s *Store) setString(ctx context.Context, fullKey, value string, ttl time.Duration) {
	if ttl <= 0 {
		return
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), s.ioTimeout)
	defer cancel()
	if err := s.rdb.Set(rctx, fullKey, value, ttl).Err(); err != nil {
		cacheRequests.WithLabelValues("write", "set_error").Inc()
	}
}

// jitteredTTL 在基础 TTL 上叠加 [0, jitter] 均匀随机偏移量，打散热点缓存过期时间以防止缓存雪崩。
func jitteredTTL(base, jitter time.Duration) time.Duration {
	if base <= 0 {
		return 0
	}
	if jitter <= 0 {
		return base
	}
	return base + time.Duration(rand.Int64N(int64(jitter)+1))
}
