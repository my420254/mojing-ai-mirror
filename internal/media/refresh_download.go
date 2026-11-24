package media

import (
	"context"
	"errors"
	"net/http"
	"net/url"
	"strings"

	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

// RefreshRequest describes a single or batch media presign request from mojing_agent.
type RefreshRequest struct {
	URL       string   `json:"url"`
	URLs      []string `json:"urls"`
	AssetID   string   `json:"asset_id"`
	ObjectKey string   `json:"object_key"`
	UserID    string   `json:"user_id"`
}

// RefreshResult holds the refreshed presigned download URL(s).
type RefreshResult struct {
	DownloadURL  string            `json:"download_url,omitempty"`
	DownloadURLs map[string]string `json:"download_urls,omitempty"`
}

// RefreshMedia signs single or batch media references exclusively using Backend TOS credentials.
func (h *Handler) RefreshMedia(ctx context.Context, req RefreshRequest) (*RefreshResult, error) {
	if len(req.URLs) > 0 {
		out := make(map[string]string, len(req.URLs))
		var firstURL string
		for _, raw := range req.URLs {
			u := strings.TrimSpace(raw)
			if u == "" {
				continue
			}
			dl, err := h.refreshSingle(ctx, u, "", "", req.UserID)
			if err != nil {
				return nil, err
			}
			out[u] = dl
			if firstURL == "" {
				firstURL = dl
			}
		}
		return &RefreshResult{DownloadURL: firstURL, DownloadURLs: out}, nil
	}
	dl, err := h.refreshSingle(ctx, req.URL, req.AssetID, req.ObjectKey, req.UserID)
	if err != nil {
		return nil, err
	}
	return &RefreshResult{DownloadURL: dl}, nil
}

// RefreshDownloadURL returns a freshly presigned GET URL for agent vision calls.
func (h *Handler) RefreshDownloadURL(ctx context.Context, rawURL string) (string, error) {
	return h.refreshSingle(ctx, rawURL, "", "", "")
}

func (h *Handler) refreshSingle(ctx context.Context, rawURL, assetID, explicitKey, userID string) (string, error) {
	rawURL = strings.TrimSpace(rawURL)
	assetID = strings.TrimSpace(assetID)
	explicitKey = strings.Trim(strings.TrimSpace(explicitKey), "/")
	userID = strings.TrimSpace(userID)

	if assetID != "" {
		asset, err := h.loadAsset(ctx, assetID)
		if err != nil {
			return "", err
		}
		if owner, _ := asset["user_id"].(string); userID != "" && owner != "" && owner != userID {
			return "", httpx.NotAuthorized("MEDIA_FORBIDDEN")
		}
		return h.downloadURL(ctx, asset)
	}

	if explicitKey != "" {
		return h.presignVerifiedObjectKey(ctx, explicitKey, userID)
	}

	if rawURL == "" {
		return "", httpx.InvalidParameter("MEDIA_URL_REQUIRED")
	}
	if kind, id, ok := imageDownloadTarget(rawURL); ok {
		switch kind {
		case "asset":
			asset, err := h.loadAsset(ctx, id)
			if err != nil {
				return "", err
			}
			if owner, _ := asset["user_id"].(string); userID != "" && owner != "" && owner != userID {
				return "", httpx.NotAuthorized("MEDIA_FORBIDDEN")
			}
			return h.downloadURL(ctx, asset)
		case "capture":
			return h.captureDownloadURLForUser(ctx, id, userID)
		}
	}
	objectKey, ok := photoObjectKey(h.volc, rawURL)
	if !ok {
		return "", httpx.InvalidParameter("MEDIA_URL_NOT_REFRESHABLE")
	}
	return h.presignVerifiedObjectKey(ctx, objectKey, userID)
}

func (h *Handler) presignVerifiedObjectKey(ctx context.Context, objectKey, userID string) (string, error) {
	if h == nil || h.db == nil {
		return "", httpx.Unavailable("MEDIA_STORE_UNAVAILABLE")
	}
	var storedKey, ownerID string
	err := h.db.QueryRow(ctx, `
		select object_key, coalesce(user_id::text, '')
		from backend.media_assets
		where object_key = $1
		  and upload_status = 'uploaded'
		  and deleted = false
		order by created_at desc
		limit 1
	`, objectKey).Scan(&storedKey, &ownerID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", httpx.NotFound("MEDIA_NOT_FOUND")
	}
	if err != nil {
		return "", err
	}
	if userID != "" && ownerID != "" && ownerID != userID {
		return "", httpx.NotAuthorized("MEDIA_FORBIDDEN")
	}
	return h.presignedURL(http.MethodGet, storedKey, "")
}

func (h *Handler) captureDownloadURL(ctx context.Context, commandID string) (string, error) {
	return h.captureDownloadURLForUser(ctx, commandID, "")
}

func (h *Handler) captureDownloadURLForUser(ctx context.Context, commandID, userID string) (string, error) {
	if h == nil || h.db == nil {
		return "", httpx.Unavailable("MEDIA_STORE_UNAVAILABLE")
	}
	var objectKey, ownerID string
	err := h.db.QueryRow(ctx, `
		select ma.object_key, coalesce(ma.user_id::text, dc.user_id::text, '')
		from backend.media_assets ma
		join backend.device_commands dc on dc.id=ma.source_command_id and dc.deleted=false
		where dc.command_id=$1 and dc.status='ack_success' and ma.upload_status='uploaded' and ma.deleted=false
	`, commandID).Scan(&objectKey, &ownerID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", httpx.NotFound("CAPTURE_MEDIA_NOT_READY")
	}
	if err != nil {
		return "", err
	}
	if userID != "" && ownerID != "" && ownerID != userID {
		return "", httpx.NotAuthorized("MEDIA_FORBIDDEN")
	}
	return h.presignedURL(http.MethodGet, objectKey, "")
}

func imageDownloadTarget(rawURL string) (kind, id string, ok bool) {
	parsed, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil || parsed.Host == "" {
		return "", "", false
	}
	path := strings.Trim(parsed.EscapedPath(), "/")
	for _, prefix := range []string{"api/mojing/", "mojing/app-api/", "app-api/mojing/"} {
		if strings.HasPrefix(path, prefix) {
			path = strings.TrimPrefix(path, prefix)
			break
		}
	}
	switch {
	case strings.HasPrefix(path, "media/assets/"):
		id = singlePathID(strings.TrimPrefix(path, "media/assets/"))
		kind = "asset"
	case strings.HasPrefix(path, "media/captures/"):
		id = singlePathID(strings.TrimPrefix(path, "media/captures/"))
		kind = "capture"
	default:
		return "", "", false
	}
	if id == "" {
		return "", "", false
	}
	return kind, id, true
}

func photoObjectKey(volc config.VolcTOS, rawURL string) (string, bool) {
	parsed, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil || parsed.Host == "" {
		return "", false
	}
	bucket := strings.ToLower(strings.TrimSpace(volc.PhotoBucket))
	if bucket == "" {
		return "", false
	}
	host := strings.ToLower(parsed.Hostname())
	endpoints := photoEndpoints(volc)
	path := strings.Trim(parsed.EscapedPath(), "/")
	if path == "" {
		return "", false
	}
	for _, endpoint := range endpoints {
		if host == bucket+"."+endpoint {
			return path, true
		}
		if host == endpoint && strings.HasPrefix(path, bucket+"/") {
			key := strings.TrimPrefix(path, bucket+"/")
			if key != "" {
				return key, true
			}
		}
	}
	return "", false
}

func photoEndpoints(volc config.VolcTOS) []string {
	seen := map[string]struct{}{}
	var endpoints []string
	for _, raw := range []string{volc.Endpoint, volc.PublicEndpoint} {
		endpoint := endpointHost(raw)
		if endpoint == "" {
			continue
		}
		if _, ok := seen[endpoint]; ok {
			continue
		}
		seen[endpoint] = struct{}{}
		endpoints = append(endpoints, endpoint)
	}
	return endpoints
}

func endpointHost(raw string) string {
	raw = strings.ToLower(strings.TrimSpace(raw))
	raw = strings.TrimPrefix(raw, "https://")
	raw = strings.TrimPrefix(raw, "http://")
	raw = strings.Trim(raw, "/")
	if raw == "" {
		return ""
	}
	if parsed, err := url.Parse("https://" + raw); err == nil && parsed.Hostname() != "" {
		return parsed.Hostname()
	}
	return raw
}

func singlePathID(raw string) string {
	id, err := url.PathUnescape(strings.Trim(raw, "/"))
	if err != nil {
		return ""
	}
	id = strings.TrimSpace(id)
	if id == "" || strings.Contains(id, "/") {
		return ""
	}
	return id
}
