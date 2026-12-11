// Package main implements a stepped concurrency load tester (10 -> 30 -> 60 -> 0)
// against the live Mojing gateway (:8000) with separated success latency and error metrics.
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"io"
	"math"
	"net/http"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type stage struct {
	name        string
	concurrency int
	duration    time.Duration
}

type metricsSnap struct {
	Goroutines int     `json:"goroutines"`
	AllocMB    float64 `json:"alloc_mb"`
}

func sampleMetrics(metricsURL string, client *http.Client) metricsSnap {
	var snap metricsSnap
	resp, err := client.Get(metricsURL)
	if err != nil {
		return snap
	}
	defer resp.Body.Close()
	sc := bufio.NewScanner(resp.Body)
	for sc.Scan() {
		line := sc.Text()
		if strings.HasPrefix(line, "go_goroutines ") {
			if v, err := strconv.ParseFloat(strings.TrimSpace(strings.TrimPrefix(line, "go_goroutines ")), 64); err == nil {
				snap.Goroutines = int(v)
			}
		} else if strings.HasPrefix(line, "go_memstats_alloc_bytes ") {
			if v, err := strconv.ParseFloat(strings.TrimSpace(strings.TrimPrefix(line, "go_memstats_alloc_bytes ")), 64); err == nil {
				snap.AllocMB = math.Round((v/(1024*1024))*100) / 100
			}
		}
	}
	return snap
}

func percentile(sorted []float64, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	idx := int(math.Ceil(p*float64(len(sorted)))) - 1
	if idx < 0 {
		idx = 0
	}
	if idx >= len(sorted) {
		idx = len(sorted) - 1
	}
	return math.Round(sorted[idx]*100) / 100
}

func main() {
	baseURL := flag.String("base-url", "http://127.0.0.1:8000", "Gateway base URL")
	metricsURL := flag.String("metrics-url", "http://127.0.0.1:8011/metrics", "Backend metrics URL")
	token := flag.String("token", "", "Bearer JWT token for authenticated APIs")
	stageSec := flag.Int("stage-sec", 10, "Duration in seconds for each active stage")
	cooldownSec := flag.Int("cooldown-sec", 5, "Cooldown duration in seconds at 0 concurrency")
	flag.Parse()

	transport := &http.Transport{
		Proxy:               nil,
		MaxIdleConns:        200,
		MaxIdleConnsPerHost: 200,
		IdleConnTimeout:     60 * time.Second,
	}
	client := &http.Client{Transport: transport, Timeout: 5 * time.Second}

	endpoints := []string{"/gateway/health"}
	if *token != "" {
		endpoints = []string{
			"/api/mojing/auth/me",
			"/api/mojing/tasks",
			"/api/mojing/chat/sessions",
			"/api/mojing/skincare-cabinet/products",
		}
	}

	stages := []stage{
		{name: "warmup_10", concurrency: 10, duration: time.Duration(*stageSec) * time.Second},
		{name: "peak_30", concurrency: 30, duration: time.Duration(*stageSec) * time.Second},
		{name: "stress_60", concurrency: 60, duration: time.Duration(*stageSec) * time.Second},
	}

	baseline := sampleMetrics(*metricsURL, client)

	var totalReqs atomic.Int64
	var okReqs atomic.Int64
	var err5xx atomic.Int64
	var errOther atomic.Int64
	var mu sync.Mutex
	var successLatencies []float64
	var peakSnap metricsSnap

	runStage := func(st stage) {
		stopAt := time.Now().Add(st.duration)
		var wg sync.WaitGroup
		wg.Add(st.concurrency)
		for w := 0; w < st.concurrency; w++ {
			go func(workerID int) {
				defer wg.Done()
				var localLat []float64
				idx := workerID
				for time.Now().Before(stopAt) {
					ep := endpoints[idx%len(endpoints)]
					idx++
					req, _ := http.NewRequest(http.MethodGet, strings.TrimRight(*baseURL, "/")+ep, nil)
					if *token != "" {
						req.Header.Set("Authorization", "Bearer "+*token)
					}
					t0 := time.Now()
					resp, err := client.Do(req)
					elapsedMs := float64(time.Since(t0).Microseconds()) / 1000.0
					totalReqs.Add(1)
					if err != nil {
						err5xx.Add(1)
						continue
					}
					body, _ := io.ReadAll(resp.Body)
					resp.Body.Close()
					if resp.StatusCode >= 500 {
						err5xx.Add(1)
						continue
					}
					if resp.StatusCode < 200 || resp.StatusCode >= 300 {
						errOther.Add(1)
						continue
					}
					bizOK := true
					if strings.Contains(resp.Header.Get("Content-Type"), "application/json") {
						var env struct {
							Code *int `json:"code"`
						}
						if json.Unmarshal(body, &env) == nil && env.Code != nil && *env.Code != 0 {
							bizOK = false
						}
					}
					if !bizOK {
						errOther.Add(1)
						continue
					}
					okReqs.Add(1)
					localLat = append(localLat, elapsedMs)
					time.Sleep(25 * time.Millisecond)
				}
				mu.Lock()
				successLatencies = append(successLatencies, localLat...)
				mu.Unlock()
			}(w)
		}
		time.Sleep(st.duration / 2)
		snap := sampleMetrics(*metricsURL, client)
		if snap.Goroutines > peakSnap.Goroutines {
			peakSnap = snap
		}
		wg.Wait()
	}

	tStart := time.Now()
	for _, st := range stages {
		runStage(st)
	}
	totalWallSec := time.Since(tStart).Seconds()
	time.Sleep(time.Duration(*cooldownSec) * time.Second)
	after := sampleMetrics(*metricsURL, client)

	sort.Float64s(successLatencies)
	tot := totalReqs.Load()
	e5 := err5xx.Load()
	eo := errOther.Load()
	err5xxRate := 0.0
	if tot > 0 {
		err5xxRate = math.Round((float64(e5)/float64(tot))*100000) / 100000
	}
	p50 := percentile(successLatencies, 0.50)
	p95 := percentile(successLatencies, 0.95)
	p99 := percentile(successLatencies, 0.99)
	rps := math.Round((float64(tot)/totalWallSec)*10) / 10
	passed := p95 <= 500.0 && err5xxRate < 0.005 && eo == 0

	report := map[string]any{
		"base_url":         *baseURL,
		"endpoints":        endpoints,
		"stages":           "10->30->60->0",
		"total_requests":   tot,
		"success_requests": okReqs.Load(),
		"error_5xx":        e5,
		"error_5xx_rate":   err5xxRate,
		"error_other":      eo,
		"rps":              rps,
		"success_p50_ms":   p50,
		"success_p95_ms":   p95,
		"success_p99_ms":   p99,
		"baseline_metrics": baseline,
		"peak_metrics":     peakSnap,
		"cooldown_metrics": after,
		"passed":           passed,
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	_ = enc.Encode(report)
	if !passed {
		os.Exit(1)
	}
}
