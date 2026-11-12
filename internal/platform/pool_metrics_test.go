package platform

import (
	"context"
	"strings"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus/testutil"
)

func TestPoolCollectorReportsStat(t *testing.T) {
	cfg, err := pgxpool.ParseConfig("postgres://u@127.0.0.1:1/db?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	cfg.MaxConns = 7
	pool, err := pgxpool.NewWithConfig(context.Background(), cfg) // lazy: no connection is made
	if err != nil {
		t.Fatal(err)
	}
	defer pool.Close()

	want := `
# HELP mojing_pg_pool_max_connections Configured pool size.
# TYPE mojing_pg_pool_max_connections gauge
mojing_pg_pool_max_connections 7
`
	collector := NewPoolCollector(pool)
	if err := testutil.CollectAndCompare(collector, strings.NewReader(want), "mojing_pg_pool_max_connections"); err != nil {
		t.Fatal(err)
	}
	if n := testutil.CollectAndCount(collector); n != 8 {
		t.Fatalf("metrics = %d, want 8", n)
	}
}
