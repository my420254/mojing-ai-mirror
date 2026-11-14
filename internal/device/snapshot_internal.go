// 文件定位：设备完整快照读取与 Redis 缓存协同（internal/device/snapshot_internal.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 当硬件端通过 MQTT 上报全量状态（MQTTState）或内部需要查询设备静态档案 + 实时运行时指标时，
// 通过 Cache-Aside + Singleflight + TTL 抖动策略高效地组装设备快照。
package device

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/cache"
	"mojing-backend/internal/httpx"
)

// deviceSnapshot 读取指定设备的静态信息与实时运行时状态快照（带 Redis Cache-Aside 缓存）。
//
// 缓存防穿透 / 防击穿 / 防雪崩机制（由 cache.GetOrLoadJSON 统一提供）：
//   - 缓存 Key: "device:snapshot:<deviceID>"（由 deviceSnapshotCacheKey 生成并自动拼接命名空间前缀）。
//   - TTL 与抖动: 基础过期时间 30s + [0, 5s] 随机抖动，打散批量设备同时失效导致的数据库尖峰（防雪崩）。
//   - 击穿防护: 同进程内相同 key 通过 singleflight.Group 合并并发回源请求，仅放行 1 个 goroutine 查询 PostgreSQL。
//   - 穿透防护: 当 loader 返回 httpx.IsNotFound 错误时，写入 "__MOJING_NULL__" 空哨兵（TTL 30s+抖动），拦截恶意不存在 ID 探测。
//   - 降级策略: Redis 未启用或临时不可用时，Fail-Open 直接回源 PostgreSQL。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 目标设备 UUID。
//
// 返回值：
//   - map[string]any: 包含 device_id/device_code/lifecycle_state/firmware 与嵌套 runtime 对象的快照。
//   - error: 设备不存在或已软删除时返回 httpx.NotFound("DEVICE_NOT_FOUND")。
func (h *Handler) deviceSnapshot(ctx context.Context, deviceID string) (map[string]any, error) {
	return cache.GetOrLoadJSON[map[string]any](
		ctx,
		h.cache,
		"device_snapshot",
		deviceSnapshotCacheKey(deviceID),
		30*time.Second,
		5*time.Second,
		func(loadCtx context.Context) (map[string]any, error) {
			var code, typ, life, name, fw, online, mqtt string
			var lastConn, lastMsg *time.Time
			var batt, sig, vol, bri, ct *int
			// 左连接 device_state_current：即使设备刚注册尚未上报过心跳/状态，
			// 也能通过 coalesce 兜底返回 online_state='unknown'、mqtt_state='unknown'。
			err := h.pool.QueryRow(loadCtx, `
		select d.device_code, d.device_type, d.lifecycle_status, coalesce(d.display_name,''),
		       coalesce(d.current_firmware_version,''),
		       coalesce(st.online_state,'unknown'), coalesce(st.mqtt_state,'unknown'),
		       st.last_connected_at, st.last_message_at,
		       st.battery_percent, st.signal_percent, st.volume_percent, st.brightness_percent, st.color_temp_percent
		from backend.devices d
		left join backend.device_state_current st on st.device_id=d.id and st.deleted=false
		where d.id=$1 and d.deleted=false
	`, deviceID).Scan(&code, &typ, &life, &name, &fw, &online, &mqtt, &lastConn, &lastMsg, &batt, &sig, &vol, &bri, &ct)
			if errors.Is(err, pgx.ErrNoRows) {
				// 触发 IsNotFound 判断，进而写入缓存空哨兵以防缓存穿透。
				return nil, httpx.NotFound("DEVICE_NOT_FOUND")
			}
			if err != nil {
				return nil, err
			}
			// 组装统一硬件状态快照响应；可空指针字段通过 nilInt/isoTimePtr 保持 JSON null 语义。
			return map[string]any{
				"device_id": deviceID, "device_code": code, "device_type": typ,
				"display_name": name, "lifecycle_state": life, "firmware": fw,
				"runtime": map[string]any{
					"online_state": online, "mqtt_state": mqtt,
					"last_connected_at": isoTimePtr(lastConn), "last_message_at": isoTimePtr(lastMsg),
					"battery_percent": nilInt(batt), "signal_percent": nilInt(sig),
					"volume_percent": nilInt(vol), "brightness_percent": nilInt(bri),
					"color_temp_percent": nilInt(ct),
				},
			}, nil
		},
		httpx.IsNotFound,
		func() error { return httpx.NotFound("DEVICE_NOT_FOUND") },
	)
}

// nilInt 将 *int 安全拆箱为 any：指针为 nil 时返回无类型 nil（序列化为 JSON null），否则返回具体整型值。
func nilInt(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}
