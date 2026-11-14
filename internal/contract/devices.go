package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

// 设备与配网域契约用到的确定性占位 UUID 及 UserA 绑定手机号。
const (
	missingDevice  = "00000000-0000-4000-8000-0000000000d1" // 数据库中不存在的设备 UUID
	missingPairing = "00000000-0000-4000-8000-0000000000d2" // 数据库中不存在的配网会话 UUID
	devicePhone    = "13800138000"                          // 授予 UserA 的合法手机号，使其通过配网前置手机号检查
)

// pairingVolatile 忽略创建配网会话时随机生成的会话 ID、配网凭证与过期时间。
var pairingVolatile = []string{"pairing_session_id", "pairing_token", "expires_at"}

// Devices 定义硬件魔镜设备管理与蓝牙/Wi-Fi 配网域（/api/mojing/devices/* 与 /api/mojing/device-pairing/*）的黄金契约模块。
// 覆盖范围：
//   - 我的设备列表（鉴权与空列表返回）；
//   - 配网会话创建（operation_type 校验、reconfigure 缺少或未绑定设备、UserB 无手机号触发 USER_PHONE_REQUIRED、UserA 成功创建）；
//   - 设备绑定（DEVICE_NOT_FOUND）、状态快照、下发控制指令、设为默认设备与解绑在未绑定设备下的错误码契约。
var Devices = Module{
	Name: "devices",
	Seed: SeedDevices,
	Cases: []Case{
		// 1. 我的设备列表
		{Name: "my without token", Method: "GET", Path: "/api/mojing/devices/my"},
		{Name: "my empty", Method: "GET", Path: "/api/mojing/devices/my", Token: "a"},
		{Name: "my other user", Method: "GET", Path: "/api/mojing/devices/my", Token: "b"},

		// 2. 配网会话创建与状态查询
		{Name: "pairing without token", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Body: `{}`},
		{Name: "pairing invalid operation", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"operation_type":"nope"}`},
		{Name: "pairing reconfigure missing device", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"operation_type":"reconfigure"}`},
		{Name: "pairing reconfigure unbound", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"operation_type":"reconfigure","device_id":"` + missingDevice + `"}`},
		{Name: "pairing create without phone", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "b", Body: `{}`},
		{Name: "pairing create", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"device_hint":"mirror"}`, Ignore: pairingVolatile},
		{Name: "pairing status missing", Method: "GET", Path: "/api/mojing/device-pairing/sessions/" + missingPairing, Token: "a"},

		// 3. 绑定、快照、控制指令、默认设备与解绑在设备不存在/未绑定场景下的拦截
		{Name: "bind without token", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/bind", Body: `{}`},
		{Name: "bind missing device", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/bind", Token: "a", Body: `{}`},
		{Name: "snapshot unbound", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/snapshot", Token: "a"},
		{Name: "command unbound", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/commands", Token: "a",
			Body: `{"command_id":"c1","command":"set_volume","data":{"volume":1}}`},
		{Name: "set default unbound", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/default", Token: "a"},
		{Name: "unbind missing", Method: "DELETE", Path: "/api/mojing/devices/" + missingDevice + "/bind", Token: "a"},
	},
}

// SeedDevices 重置夹具用户、清理历史配网会话，并为 UserA 设置已验证手机号（devicePhone）
// 以区分 UserA（已绑手机 -> 可创建配网会话、bind 时推进到 DEVICE_NOT_FOUND）与 UserB（未绑手机 -> 拦截于 USER_PHONE_REQUIRED）。
func SeedDevices(ctx context.Context, db *pgxpool.Pool) error {
	if err := SeedUsers(ctx, db); err != nil {
		return err
	}
	// 先解除其他历史测试行可能占用的相同手机号唯一索引冲突，再赋给 UserA。
	if _, err := db.Exec(ctx, `
		update backend.users set mobile = null, has_phone_identity = false
		where mobile = $1 and id <> $2`, devicePhone, UserA); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.device_pairing_sessions where user_id in ($1, $2)`, UserA, UserB); err != nil {
		return err
	}
	_, err := db.Exec(ctx, `
		update backend.users set mobile = $2, has_phone_identity = true where id = $1`, UserA, devicePhone)
	return err
}
