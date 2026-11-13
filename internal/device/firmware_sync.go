package device

import (
	"context"

	"mojing-backend/internal/httpx"
)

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
	versionName := firstText(reqString(result, "version_name"), reqString(result, "version"), reqString(result, "current_firmware_version"))
	versionCode, hasCode := numericResult(result, "version_code")
	if versionName == "" || !hasCode {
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
	return err
}

func (h *Handler) syncFirmwareFromStateReport(ctx context.Context, deviceID string, req map[string]any) error {
	versionName := firstText(reqString(req, "firmware_version"), reqString(req, "version"), reqString(req, "current_firmware_version"))
	versionCode, hasCode := numericResult(req, "version_code")
	if !hasCode {
		versionCode, hasCode = numericResult(req, "firmware_version_code")
	}
	otaStatus := reqString(req, "ota_status")
	if otaStatus != "" && !isIn(otaStatus, "idle", "pending", "sent", "downloading", "ack_success", "ack_failed", "failed", "completed", "timeout") {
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
	return err
}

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

func nullablePositiveInt(v int) any {
	if v <= 0 {
		return nil
	}
	return v
}
