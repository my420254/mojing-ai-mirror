package device

import "context"

// ResolveDeviceID accepts either device UUID or device_code (HotGo ResolveDeviceIDByCode).
func (h *Handler) ResolveDeviceID(ctx context.Context, deviceID, deviceCode string) (string, error) {
	return h.resolveDeviceID(ctx, deviceID, deviceCode)
}
