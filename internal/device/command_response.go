// 文件定位：硬件 MQTT 指令回执状态机与业务联动同步（internal/device/command_response.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 负责处理硬件端发回的 $iot/<key>/user/response 执行结果回执：
//   - 校验指令归属（防止设备 A 伪造设备 B 的 command_id 回执）；
//   - 支持幂等重复回执（duplicate=true）与超时后迟到回执标记（late=true）；
//   - 支持 firmware_update 特殊两段式流转（accepted -> executing 并延长超时至 10 分钟，再由 success/failed 收口）；
//   - 回执成功后自动联动更新实时音量/亮度/色温状态、拍照资产上传完成标记、以及固件版本号与 OTA 状态。
package device

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// applyCommandResponse 执行设备指令回执的 CAS 状态迁移与跨子域状态联动。
//
// 状态机核心规则：
//  1. 身份校验：若提供了 mqttKey，必须能关联到该指令所属 device_id 的凭证记录，否则返回 DEVICE_COMMAND_NOT_FOUND；
//  2. 两段式 OTA 受理：firmware_update 收到 status="accepted" 时调用 firmwareUpdateAccepted 进入 executing 态；
//  3. 终态幂等保护：若数据库已是 ack_success / ack_failed / timeout，不覆盖原结果，返回当前状态并附带 duplicate=true（若为 timeout 附加 late=true）；
//  4. OTA 顺序约束：firmware_update 在最终 success/failed 前必须先经过 executing 态（否则返回 FIRMWARE_UPDATE_NOT_ACCEPTED）；
//  5. CAS 更新与懒超时兜底：仅当处于非终态且未超过 timeout_at 时推进为 ack_success/ack_failed；
//     若因恰好超时导致影响行数为 0，则立即补写 timeout 态并返回 duplicate/late 标识；
//  6. 副作用联动：ack_success 时同步硬件回传的音量/亮度/色温到 device_state_current，对 capture_photo 触发 MarkCaptureUploaded；
//     对于 firmware_update 无论成功或失败均同步更新设备主表 OTA 状态。
func (h *Handler) applyCommandResponse(ctx context.Context, mqttKey, commandID, command, status, message string, result map[string]any, ts int64) (map[string]any, error) {
	if result == nil {
		result = map[string]any{}
	}
	var recID, deviceID, commandName, recStatus string
	// 查询指令主记录，同时校验可选 mqttKey 归属当前指令对应的 device_id（防跨设备伪造 ACK）。
	err := h.pool.QueryRow(ctx, `
		select dc.id::text, dc.device_id::text, dc.command_name, dc.status
		from backend.device_commands dc
		where dc.command_id=$1 and dc.deleted=false
		  and ($2='' or exists (
		    select 1 from backend.device_mqtt_credentials c
		    where c.device_id=dc.device_id and c.deleted=false and c.mqtt_device_key=$2
		  ))
	`, commandID, mqttKey).Scan(&recID, &deviceID, &commandName, &recStatus)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if command == "" {
		command = commandName
	}
	// 固件升级第一阶段回执：硬件确认收到并开始下载升级包（accepted -> executing）。
	if commandName == "firmware_update" && strings.EqualFold(status, "accepted") {
		return h.firmwareUpdateAccepted(ctx, commandID, deviceID, command, status, message, result, ts)
	}
	// 已处于终态的指令直接幂等返回，避免重复 MQTT QoS 1 投递导致状态回退或重复触发后置逻辑。
	if inSet(recStatus, "ack_success", "ack_failed", "timeout") {
		out, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			return nil, err
		}
		out["duplicate"] = true
		if recStatus == "timeout" {
			out["late"] = true
		}
		return out, nil
	}
	if commandName == "firmware_update" && recStatus != "executing" {
		return nil, httpx.Business("FIRMWARE_UPDATE_NOT_ACCEPTED")
	}
	newStatus := "ack_failed"
	var errorCode any = "DEVICE_COMMAND_ACK_FAILED"
	var errorMessage any = nullText(message)
	if strings.EqualFold(status, "success") {
		newStatus = "ack_success"
		errorCode, errorMessage = nil, nil
	}
	responsePayload := map[string]any{"command_id": commandID, "command": command, "status": status, "message": message, "result": result, "timestamp": ts}
	responseJSON, err := json.Marshal(responsePayload)
	if err != nil {
		return nil, err
	}
	// 带时间与状态条件的原子 CAS 更新：同时在 capture_photo 成功时将 result_ready 置为 true。
	tag, err := h.pool.Exec(ctx, `
		update backend.device_commands
		set status=$2, response_payload=$3::jsonb, acked_at=now(),
		    result_ready = case when command_name = 'capture_photo' and $2 = 'ack_success' then true else result_ready end,
		    result_at = case when command_name = 'capture_photo' and $2 = 'ack_success' then coalesce(result_at, now()) else result_at end,
		    error_code=$4, error_message=$5, updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent','executing')
		  and (timeout_at is null or timeout_at > now())
	`, commandID, newStatus, string(responseJSON), errorCode, errorMessage)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		// 若未能更新，说明并发写入了终态或刚好跨越了 timeout_at；补写懒超时后再查询最新状态返回。
		if _, execErr := h.pool.Exec(ctx, `
			update backend.device_commands
			set status='timeout', error_code='DEVICE_COMMAND_TIMEOUT', error_message='command timed out',
			    acked_at=now(), updated_at=now()
			where command_id=$1 and deleted=false
			  and status in ('created','accepted','published','sent','executing')
			  and timeout_at is not null and timeout_at <= now()
		`, commandID); execErr != nil {
			slog.WarnContext(ctx, "device.command.lazy_timeout_failed", "command_id", commandID, "err", execErr)
		}
		out, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			return nil, err
		}
		out["duplicate"] = true
		if out["status"] == "timeout" {
			out["late"] = true
		}
		h.notifyCommand(commandID)
		return out, nil
	}
	if newStatus == "ack_success" {
		if syncErr := h.syncRuntimeFromCommandResult(ctx, deviceID, result); syncErr != nil {
			slog.WarnContext(ctx, "device.command.sync_runtime_failed", "device_id", deviceID, "command_id", commandID, "err", syncErr)
		}
		if commandName == "capture_photo" {
			h.finalizeCaptureAck(ctx, recID, result)
		}
	}
	if commandName == "firmware_update" {
		if syncErr := h.syncFirmwareFromCommandResult(ctx, deviceID, commandID, newStatus, message, result); syncErr != nil {
			slog.WarnContext(ctx, "device.command.sync_firmware_failed", "device_id", deviceID, "command_id", commandID, "err", syncErr)
		}
	}
	h.notifyCommand(commandID)
	return h.commandStatus(ctx, deviceID, commandID)
}

// firmwareUpdateAccepted 处理 firmware_update 的阶段一 "accepted" 回执：
// 将指令迁移为 executing，并将 timeout_at 延长至当前时间 +10 分钟以容纳硬件下载与刷写固件耗时，
// 同时将设备主表的 ota_status 更新为 'downloading' 并失效设备缓存。
func (h *Handler) firmwareUpdateAccepted(ctx context.Context, commandID, deviceID, command, status, message string, result map[string]any, ts int64) (map[string]any, error) {
	responsePayload := map[string]any{"command_id": commandID, "command": command, "status": status, "message": message, "result": result, "timestamp": ts}
	responseJSON, err := json.Marshal(responsePayload)
	if err != nil {
		return nil, err
	}
	var updatedDevice string
	err = h.pool.QueryRow(ctx, `
		update backend.device_commands
		set status='executing', response_payload=$2::jsonb, acked_at=now(),
		    timeout_at=now()+interval '10 minutes', error_code=null, error_message=null, updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent')
		  and (timeout_at is null or timeout_at > now())
		returning device_id::text
	`, commandID, string(responseJSON)).Scan(&updatedDevice)
	if err == nil && updatedDevice != "" {
		if _, execErr := h.pool.Exec(ctx, `
			update backend.devices set ota_status='downloading', last_ota_command_id=$2, updated_at=now()
			where id=$1 and deleted=false
		`, updatedDevice, commandID); execErr != nil {
			slog.WarnContext(ctx, "device.firmware.accepted_ota_update_failed", "device_id", updatedDevice, "command_id", commandID, "err", execErr)
		}
		h.invalidateDeviceCache(ctx, updatedDevice)
	}
	out, err := h.commandStatus(ctx, deviceID, commandID)
	if err != nil {
		return nil, err
	}
	if updatedDevice == "" {
		out["duplicate"] = true
		if out["status"] == "timeout" {
			out["late"] = true
		}
	}
	return out, nil
}

// syncRuntimeFromCommandResult 从指令执行成功的 result 中提取硬件最新音量、亮度、色温百分比，
// 即时回写到 backend.device_state_current 并失效 Redis 缓存，缩短控制指令执行后状态刷新的延迟。
func (h *Handler) syncRuntimeFromCommandResult(ctx context.Context, deviceID string, result map[string]any) error {
	values := map[string]*int{}
	if v, ok := numericResult(result, "current_volume"); ok {
		values["volume_percent"] = &v
	}
	if v, ok := numericResult(result, "current_brightness"); ok {
		values["brightness_percent"] = &v
	}
	if v, ok := numericResult(result, "color_temp_percentage"); ok {
		values["color_temp_percent"] = &v
	}
	if len(values) == 0 {
		return nil
	}
	if err := h.ensureDeviceState(ctx, deviceID); err != nil {
		return err
	}
	_, err := h.pool.Exec(ctx, `
		update backend.device_state_current
		set volume_percent=coalesce($2,volume_percent),
		    brightness_percent=coalesce($3,brightness_percent),
		    color_temp_percent=coalesce($4,color_temp_percent),
		    updated_at=now()
		where device_id=$1 and deleted=false
	`, deviceID, intPtrVal(values["volume_percent"]), intPtrVal(values["brightness_percent"]), intPtrVal(values["color_temp_percent"]))
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}
