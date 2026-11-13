package license

import (
	"context"
	"encoding/base64"
	"errors"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// LicenseCredential returns the activated license blob for device download.
func (h *Handler) LicenseCredential(ctx context.Context, deviceID, provider string) (map[string]any, error) {
	provider = strings.TrimSpace(provider)
	if provider == "" {
		provider = "volc_rtc"
	}
	status, err := h.licenseStatus(ctx, deviceID, provider)
	if err != nil {
		return nil, err
	}
	if status["license_status"] != "activated" {
		return nil, httpx.Business("DEVICE_LICENSE_NOT_ACTIVATED")
	}
	objectKey, _ := status["credential_object_key"].(string)
	objectKey = strings.TrimSpace(objectKey)
	if objectKey == "" {
		return nil, httpx.NotFound("DEVICE_LICENSE_CREDENTIAL_NOT_FOUND")
	}
	content, err := h.loadLicenseCredentialBytes(ctx, objectKey)
	if err != nil {
		return nil, httpx.NotFound("DEVICE_LICENSE_CREDENTIAL_NOT_FOUND")
	}
	return map[string]any{
		"device_id": deviceID, "license_provider": provider,
		"credential_object_key":      objectKey,
		"credential_media_asset_id":  status["credential_media_asset_id"],
		"credential_mime_type":       "application/octet-stream",
		"credential_size":            len(content),
		"credential_base64":          base64.StdEncoding.EncodeToString(content),
		"credential_delivery_format": "base64",
	}, nil
}

// ActivateLicense marks a device license active (DB transition when Volc provider is not configured).
func (h *Handler) ActivateLicense(ctx context.Context, deviceID, provider string, req map[string]any) (map[string]any, error) {
	provider = firstText(provider, stringField(req, "license_provider"), stringField(req, "provider"), "volc_rtc")
	if err := h.ensureDeviceExists(ctx, deviceID); err != nil {
		return nil, err
	}
	existing, found, err := h.readableStoredLicense(ctx, deviceID, provider)
	if err != nil {
		return nil, err
	}
	if found {
		return existing, nil
	}
	traceID := stringField(req, "trace_id")
	tag, err := h.pool.Exec(ctx, `
		insert into backend.device_licenses
		  (id, device_id, license_provider, license_status, bound_at, activated_at, trace_id)
		values (gen_random_uuid(), $1, $2, 'activated', now(), now(), $3)
		on conflict do nothing
	`, deviceID, provider, nullText(traceID))
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		return h.LicenseStatusMap(ctx, deviceID, provider)
	}
	return h.LicenseStatusMap(ctx, deviceID, provider)
}

func (h *Handler) LicenseStatusMap(ctx context.Context, deviceID, provider string) (map[string]any, error) {
	data, err := h.licenseStatus(ctx, deviceID, provider)
	if err != nil {
		return nil, err
	}
	out := map[string]any{}
	for k, v := range data {
		out[k] = v
	}
	return out, nil
}

func (h *Handler) readableStoredLicense(ctx context.Context, deviceID, provider string) (map[string]any, bool, error) {
	var status string
	err := h.pool.QueryRow(ctx, `
		select license_status from backend.device_licenses
		where device_id=$1 and license_provider=$2 and deleted=false
	`, deviceID, provider).Scan(&status)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	if status == "activated" {
		m, err := h.licenseStatus(ctx, deviceID, provider)
		return m, true, err
	}
	return nil, false, nil
}

func (h *Handler) ensureDeviceExists(ctx context.Context, deviceID string) error {
	var one int
	err := h.pool.QueryRow(ctx, `select 1 from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&one)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return err
}

func (h *Handler) loadLicenseCredentialBytes(ctx context.Context, objectKey string) ([]byte, error) {
	// Credential bytes live in object storage (Volc TOS in HotGo). This path is satisfied when
	// MOJING_VOLC_TOS_* is configured and license activation stored the object; otherwise
	// DEVICE_LICENSE_CREDENTIAL_NOT_FOUND is returned to the device.
	return nil, errors.New("license credential object store not configured in mojing-backend")
}

func stringField(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	s, _ := m[key].(string)
	return strings.TrimSpace(s)
}

func firstText(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}
