package media

import (
	"context"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestRewriteKeepsSignedURLWhenLookupFails(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	raw := "https://tos.example/obj/photo.jpg?X-Tos-Algorithm=TOS4-HMAC-SHA256&X-Tos-Signature=abc"
	urls := []string{raw}
	NewStable(pool).Rewrite(ctx, "00000000-0000-0000-0000-000000000001", urls)
	if urls[0] != raw {
		t.Fatalf("signed url was replaced with %s", urls[0])
	}
}
