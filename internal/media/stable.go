// Package media resolves media URLs against backend.media_assets.
package media

import (
	"context"
	"net/url"
	"strings"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Stable swaps expiring signed TOS links that the content services return for
// the stable URL of the user's uploaded asset with the same object key.
type Stable struct {
	db *pgxpool.Pool
}

func NewStable(db *pgxpool.Pool) *Stable { return &Stable{db: db} }

// URL returns the stable URL for rawURL, or rawURL itself when it is not a
// signed TOS link, the user has no live uploaded asset under that key, or the
// lookup fails.
func (s *Stable) URL(ctx context.Context, userID, rawURL string) string {
	key := signedTOSObjectKey(rawURL)
	if key == "" || s == nil || s.db == nil {
		return rawURL
	}
	var stable *string
	err := s.db.QueryRow(ctx, `
		select media_url from backend.media_assets
		where user_id = $1 and object_key = $2 and upload_status = 'uploaded' and deleted = false
		order by created_at desc limit 1`, userID, key).Scan(&stable)
	if err != nil || stable == nil || strings.TrimSpace(*stable) == "" {
		return rawURL
	}
	return *stable
}

// URLs rewrites urls in place.
func (s *Stable) URLs(ctx context.Context, userID string, urls []string) {
	for i, raw := range urls {
		urls[i] = s.URL(ctx, userID, raw)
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
