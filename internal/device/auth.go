package device

import (
	"context"
	"errors"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

// DeviceAuth is the authenticated hardware context after bearer token validation.
type DeviceAuth struct {
	TokenID    string
	DeviceID   string
	DeviceCode string
}

// RequestMeta carries headers mirrored from HotGo's MojingRequestContext.
type RequestMeta struct {
	Authorization string
	TraceID       string
}

func bearerDeviceToken(authorization string) string {
	header := strings.TrimSpace(authorization)
	if header == "" {
		return ""
	}
	token := strings.TrimSpace(strings.TrimPrefix(header, "Bearer "))
	if token == header {
		return ""
	}
	return token
}

func (h *Handler) AuthenticateDevice(ctx context.Context, req map[string]any, meta RequestMeta) (*DeviceAuth, error) {
	token := bearerDeviceToken(meta.Authorization)
	if token == "" {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_REQUIRED")
	}
	var (
		tokenID, deviceID, deviceCode, lifecycle string
		revoked                                  bool
	)
	err := h.pool.QueryRow(ctx, `
		select t.id::text, d.id::text, d.device_code, d.lifecycle_status,
		       (t.revoked_at is not null)
		from backend.device_tokens t
		join backend.devices d on d.id = t.device_id and d.deleted = false
		where t.token_hash = $1 and t.deleted = false
		order by t.created_at desc
		limit 1
	`, auth.HashSecret(token)).Scan(&tokenID, &deviceID, &deviceCode, &lifecycle, &revoked)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, httpx.NotAuthorized("DEVICE_TOKEN_INVALID")
		}
		return nil, err
	}
	if revoked {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_INVALID")
	}
	switch lifecycle {
	case "disabled":
		return nil, httpx.NotAuthorized("DEVICE_DISABLED")
	case "retired":
		return nil, httpx.NotAuthorized("DEVICE_RETIRED")
	}
	if bodyDeviceID := reqString(req, "device_id"); bodyDeviceID != "" && bodyDeviceID != deviceID {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	if bodyDeviceCode := reqString(req, "device_code"); bodyDeviceCode != "" && bodyDeviceCode != deviceCode {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	_, _ = h.pool.Exec(ctx, `
		update backend.device_tokens
		set last_used_at = now(), updated_at = now()
		where id = $1
	`, tokenID)
	return &DeviceAuth{TokenID: tokenID, DeviceID: deviceID, DeviceCode: deviceCode}, nil
}

func (h *Handler) IssueDeviceToken(ctx context.Context, deviceID string) (map[string]any, error) {
	var deviceCode string
	err := h.pool.QueryRow(ctx, `
		select device_code from backend.devices where id=$1 and deleted=false
	`, deviceID).Scan(&deviceCode)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	token := "dev_" + randomToken()
	tokenID := uuid.NewString()
	if _, err := h.pool.Exec(ctx, `
		insert into backend.device_tokens (id, device_id, token_hash, token_scope)
		values ($1,$2,$3,'hardware_api')
	`, tokenID, deviceID, auth.HashSecret(token)); err != nil {
		return nil, err
	}
	return map[string]any{
		"device_id": deviceID, "device_code": deviceCode,
		"device_token": token, "token_type": "Bearer",
	}, nil
}

func (h *Handler) deviceAuth(ctx context.Context, meta RequestMeta, req map[string]any) (*DeviceAuth, map[string]any, error) {
	if req == nil {
		req = map[string]any{}
	}
	authCtx, err := h.AuthenticateDevice(ctx, req, meta)
	if err != nil {
		return nil, nil, err
	}
	req["device_id"] = authCtx.DeviceID
	req["device_code"] = authCtx.DeviceCode
	return authCtx, req, nil
}
