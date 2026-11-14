// Package media resolves media URLs against backend.media_assets.
package media

import (
	"context"
	"log/slog"
	"net/url"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Stable swaps the expiring signed TOS links that content services return for
// the stable URL of the user's uploaded asset with the same object key.
type Stable struct {
	db *pgxpool.Pool
}

func NewStable(db *pgxpool.Pool) *Stable { return &Stable{db: db} }

// Rewrite replaces, in place, every signed TOS link in urls for which the
// user has a live uploaded asset; anything else is left as it is, also when
// the lookup fails (the signed link still works until it expires).
func (s *Stable) Rewrite(ctx context.Context, userID string, urls []string) {
	keys := make(map[string]string, len(urls))
	for _, raw := range urls {
		if key := signedTOSObjectKey(raw); key != "" {
			keys[raw] = key
		}
	}
	if len(keys) == 0 || s == nil || s.db == nil {
		return
	}
	list := make([]string, 0, len(keys))
	for _, key := range keys {
		list = append(list, key)
	}
	rows, err := s.db.Query(ctx, `
		select distinct on (object_key) object_key, media_url
		from backend.media_assets
		where user_id = $1 and object_key = any($2)
		  and upload_status = 'uploaded' and deleted = false
		  and coalesce(media_url, '') <> ''
		order by object_key, created_at desc`, userID, list)
	if err != nil {
		slog.WarnContext(ctx, "stable media query failed", "err", err)
		return
	}
	type asset struct{ Key, URL string }
	assets, err := pgx.CollectRows(rows, pgx.RowToStructByPos[asset])
	if err != nil {
		slog.WarnContext(ctx, "stable media lookup failed", "err", err)
		return
	}
	byKey := make(map[string]string, len(assets))
	for _, a := range assets {
		byKey[a.Key] = a.URL
	}
	for i, raw := range urls {
		if u, ok := byKey[keys[raw]]; ok {
			urls[i] = u
		}
	}
}

// RewriteValue walks maps and slices and rewrites signed TOS strings in place
// (deep-report pageData). Non-string leaves are left alone.
func (s *Stable) RewriteValue(ctx context.Context, userID string, value any) any {
	switch typed := value.(type) {
	case string:
		urls := []string{typed}
		s.Rewrite(ctx, userID, urls)
		return urls[0]
	case map[string]any:
		for k, v := range typed {
			typed[k] = s.RewriteValue(ctx, userID, v)
		}
		return typed
	case []any:
		for i, v := range typed {
			typed[i] = s.RewriteValue(ctx, userID, v)
		}
		return typed
	case []string:
		s.Rewrite(ctx, userID, typed)
		return typed
	default:
		return value
	}
}

func signedTOSObjectKey(rawURL string) string {
	parsed, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil || parsed.Scheme == "" || parsed.Host == "" {
		return ""
	}
	q := parsed.Query()
	if q.Get("X-Tos-Algorithm") == "" || q.Get("X-Tos-Signature") == "" {
		return ""
	}
	return strings.TrimLeft(parsed.Path, "/")
}
