package platform

import (
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus"
)

// PoolCollector reads pgxpool.Stat on every scrape. Acquire waits and an
// acquired count pinned at max are the signs the pool is too small.
type PoolCollector struct {
	pool                                      *pgxpool.Pool
	conns, maxConns                           *prometheus.Desc
	acquires, emptyAcquires, canceledAcquires *prometheus.Desc
	acquireSeconds                            *prometheus.Desc
}

func NewPoolCollector(pool *pgxpool.Pool) *PoolCollector {
	return &PoolCollector{
		pool:             pool,
		conns:            prometheus.NewDesc("mojing_pg_pool_connections", "Connections by state.", []string{"state"}, nil),
		maxConns:         prometheus.NewDesc("mojing_pg_pool_max_connections", "Configured pool size.", nil, nil),
		acquires:         prometheus.NewDesc("mojing_pg_pool_acquires_total", "Successful connection acquires.", nil, nil),
		emptyAcquires:    prometheus.NewDesc("mojing_pg_pool_empty_acquires_total", "Acquires that had to wait for a connection.", nil, nil),
		canceledAcquires: prometheus.NewDesc("mojing_pg_pool_canceled_acquires_total", "Acquires abandoned because the context ended.", nil, nil),
		acquireSeconds:   prometheus.NewDesc("mojing_pg_pool_acquire_seconds_total", "Total time spent in successful acquires.", nil, nil),
	}
}

func (c *PoolCollector) Describe(ch chan<- *prometheus.Desc) {
	for _, d := range []*prometheus.Desc{c.conns, c.maxConns, c.acquires, c.emptyAcquires, c.canceledAcquires, c.acquireSeconds} {
		ch <- d
	}
}

func (c *PoolCollector) Collect(ch chan<- prometheus.Metric) {
	s := c.pool.Stat()
	ch <- prometheus.MustNewConstMetric(c.conns, prometheus.GaugeValue, float64(s.AcquiredConns()), "acquired")
	ch <- prometheus.MustNewConstMetric(c.conns, prometheus.GaugeValue, float64(s.IdleConns()), "idle")
	ch <- prometheus.MustNewConstMetric(c.conns, prometheus.GaugeValue, float64(s.ConstructingConns()), "constructing")
	ch <- prometheus.MustNewConstMetric(c.maxConns, prometheus.GaugeValue, float64(s.MaxConns()))
	ch <- prometheus.MustNewConstMetric(c.acquires, prometheus.CounterValue, float64(s.AcquireCount()))
	ch <- prometheus.MustNewConstMetric(c.emptyAcquires, prometheus.CounterValue, float64(s.EmptyAcquireCount()))
	ch <- prometheus.MustNewConstMetric(c.canceledAcquires, prometheus.CounterValue, float64(s.CanceledAcquireCount()))
	ch <- prometheus.MustNewConstMetric(c.acquireSeconds, prometheus.CounterValue, s.AcquireDuration().Seconds())
}
