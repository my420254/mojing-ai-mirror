// 文件定位：固件 OTA 升级状态与硬件版本号同步（internal/device/firmware_sync.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 负责在两条路径上保持 backend.devices 表的固件版本与 OTA 状态一致性：
//  1. 固件下发指令（firmware_update）收到硬件回执（ack_success / ack_failed / timeout）时同步；
//  2. 硬件通过 MQTT $iot/<key>/user/status 上报运行时状态中附带固件版本/OTA 状态时同步。
package device

import (
	"context"

	"mojing-backend/internal/httpx"
)

// syncFirmwareFromCommandResult 根据 firmware_update 指令的最终回执结果更新设备表的固件版本号与 OTA 状态。
//
// 业务语义：
//   - 当 commandStatus != "ack_success"（即 ack_failed）：将 ota_status 置为 'failed'，并记录失败错误码与硬件报错信息；
//   - 当 commandStatus == "ack_success"：优先从硬件回执 result 中提取 version_name / version_code；
//     若硬件未在回执中回传版本信息，则回退读取设备表预先下发时记录的 target_firmware_version / target_firmware_version_code，
//     随后更新 current_firmware_version / current_firmware_version_code，置 ota_status='completed'，并失效设备缓存。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//   - commandID: 本次 OTA 指令的 command_id。
//   - commandStatus: 映射后的指令状态（"ack_success" 或 "ack_failed"）。
//   - message: 硬件端回传的描述信息。
//   - result: 硬件端回传的 result 负载字典。
//
// 返回值：
//   - error: 数据库更新异常。
func (h *Handler) syncFirmwareFromCommandResult(ctx context.Context, deviceID, commandID, commandStatus, message string, result map[string]any) error {
	if commandStatus != "ack_success" {
		_, err := h.pool.Exec(ctx, `
			update backend.devices
			set ota_status='failed', last_ota_command_id=$2, last_ota_result_at=now(),
			    last_ota_error_code='DEVICE_COMMAND_ACK_FAILED', last_ota_error_message=$3, updated_at=now()
			where id=$1 and deleted=false
		`, deviceID, commandID, nullText(message))
		return err
	}
	// 兼容不同固件版本上报的字段别名（version_name / version / current_firmware_version）。
	versionName := firstText(reqString(result, "version_name"), reqString(result, "version"), reqString(result, "current_firmware_version"))
	versionCode, hasCode := numericResult(result, "version_code")
	if versionName == "" || !hasCode {
		// 回退读取下发升级任务时写入的目标版本元数据，防止硬件简单回复 success 导致版本号未更新。
		var storedName string
		var storedCode int
		_ = h.pool.QueryRow(ctx, `
			select coalesce(target_firmware_version,''), coalesce(target_firmware_version_code,0)
			from backend.devices where id=$1 and deleted=false
		`, deviceID).Scan(&storedName, &storedCode)
		if versionName == "" {
			versionName = storedName
		}
		if !hasCode {
			versionCode, hasCode = storedCode, storedCode > 0
		}
	}
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set current_firmware_version=coalesce($2,current_firmware_version),
		    current_firmware_version_code=coalesce($3,current_firmware_version_code),
		    ota_status='completed', last_ota_command_id=$4, last_ota_result_at=now(),
		    last_ota_error_code=null, last_ota_error_message=null, updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, nullText(versionName), nullablePositiveInt(versionCode), commandID)
	if err == nil {
		// 固件版本与状态变更后立即失效 device:status 与 device:snapshot 缓存，保证三端读取到最新版本号。
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

// syncFirmwareFromStateReport 在设备状态上报（MQTTState）时同步提取并更新固件版本与 OTA 状态。
//
// 校验规则：
//   - 若请求携带 ota_status，必须在合法枚举集合内（idle/pending/sent/downloading/ack_success/ack_failed/failed/completed/timeout），
//     否则返回 httpx.InvalidParameter("DEVICE_STATE_INVALID")；
//   - 若版本名称、版本号、OTA 状态均未携带，则直接跳过写库（避免无意义的写放大与缓存失效）。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//   - req: 状态上报载荷字典。
//
// 返回值：
//   - error: 参数枚举非法或数据库执行错误。
func (h *Handler) syncFirmwareFromStateReport(ctx context.Context, deviceID string, req map[string]any) error {
	versionName := firstText(reqString(req, "firmware_version"), reqString(req, "version"), reqString(req, "current_firmware_version"))
	versionCode, hasCode := numericResult(req, "version_code")
	if !hasCode {
		versionCode, hasCode = numericResult(req, "firmware_version_code")
	}
	otaStatus := reqString(req, "ota_status")
	if otaStatus != "" && !inSet(otaStatus, "idle", "pending", "sent", "downloading", "ack_success", "ack_failed", "failed", "completed", "timeout") {
		return httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
	if versionName == "" && !hasCode && otaStatus == "" {
		return nil
	}
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set current_firmware_version=coalesce($2,current_firmware_version),
		    current_firmware_version_code=coalesce($3,current_firmware_version_code),
		    ota_status=coalesce($4,ota_status),
		    last_ota_result_at=case when $4 is null then last_ota_result_at else now() end,
		    updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, nullText(versionName), nullablePositiveInt(versionCode), nullText(otaStatus))
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

// syncFirmwareCommandTimeout 在 firmware_update 指令超时时同步将设备主表的 ota_status 标记为 'timeout'。
//
// 参数：
//   - ctx: 请求上下文。
//   - deviceID: 设备 UUID。
//   - commandID: 超时的 OTA 指令 ID。
//
// 返回值：
//   - error: 数据库更新异常。
func (h *Handler) syncFirmwareCommandTimeout(ctx context.Context, deviceID, commandID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.devices
		set ota_status='timeout', last_ota_command_id=$2, last_ota_result_at=now(),
		    last_ota_error_code='DEVICE_COMMAND_TIMEOUT', last_ota_error_message='command timed out',
		    updated_at=now()
		where id=$1 and deleted=false
	`, deviceID, commandID)
	return err
}

// nullablePositiveInt 将非正整数转换为 SQL NULL（nil），防止把 0 或负数覆盖写入有效版本号。
func nullablePositiveInt(v int) any {
	if v <= 0 {
		return nil
	}
	return v
}
