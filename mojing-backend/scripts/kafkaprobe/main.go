// Command kafkaprobe checks, step by step, whether this machine can consume
// from the configured Kafka: TCP, TLS, SASL, metadata, and whether every
// advertised broker address is reachable. A cluster that advertises VPC
// addresses passes the first steps and then times out in the consumer.
//
// Addresses are not printed, only whether they are private and reachable.
//
//	MOJING_CONFIG_FILE=config/cloud-shadow.yaml MOJING_WORKER_MODE=shadow go run ./scripts/kafkaprobe
package main

import (
	"context"
	"crypto/tls"
	"fmt"
	"net"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"mojing-backend/internal/config"
	"mojing-backend/internal/mq"
)

func main() {
	if err := run(); err != nil {
		fmt.Println("FAIL", redact(err.Error()))
		os.Exit(1)
	}
}

var ipPort = regexp.MustCompile(`\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b`)

// redact hides addresses inside library errors, except the 198.18/15
// benchmark range that proxy TUN modes use as a fake source address: seeing
// it means the traffic goes through a local proxy.
func redact(s string) string {
	return ipPort.ReplaceAllStringFunc(s, func(m string) string {
		if strings.HasPrefix(m, "198.18.") || strings.HasPrefix(m, "198.19.") {
			return m + "(local proxy TUN)"
		}
		return "<addr>"
	})
}

func step(name string, start time.Time, err error) error {
	if err != nil {
		return fmt.Errorf("%s: %w", name, err)
	}
	fmt.Printf("ok   %-34s %s\n", name, time.Since(start).Round(time.Millisecond))
	return nil
}

func run() error {
	cfg, err := config.LoadWorker()
	if err != nil {
		return err
	}
	k := cfg.Kafka
	settings := mq.Settings{Brokers: k.Brokers, SecurityProtocol: k.SecurityProtocol, SASLMechanism: k.SASLMechanism,
		UserName: k.UserName, Password: k.Password, SSLCALocation: k.SSLCALocation, SSLVerify: k.SSLVerify}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	addr := k.Brokers[0]
	fmt.Printf("bootstrap: %s, protocol %s, mechanism %s\n", describe(addr), k.SecurityProtocol, k.SASLMechanism)

	start := time.Now()
	raw, err := (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", addr)
	if err := step("tcp connect", start, err); err != nil {
		return err
	}
	start = time.Now()
	tc := tls.Client(raw, &tls.Config{InsecureSkipVerify: true, ServerName: host(addr)}) //nolint:gosec // probe only reports the handshake
	_ = tc.SetDeadline(time.Now().Add(10 * time.Second))
	err = tc.HandshakeContext(ctx)
	_ = tc.Close()
	if err := step("tls handshake", start, err); err != nil {
		return fmt.Errorf("%w (TCP was accepted but nothing answered: a local proxy accepted the connection, "+
			"or the broker's IP allowlist does not include this machine's egress IP)", err)
	}

	dialer, err := mq.Dialer(settings)
	if err != nil {
		return err
	}
	start = time.Now()
	conn, err := dialer.DialContext(ctx, "tcp", addr)
	if err := step("kafka dial + sasl auth", start, err); err != nil {
		return err
	}
	defer conn.Close()
	start = time.Now()
	brokers, err := conn.Brokers()
	if err := step("metadata", start, err); err != nil {
		return err
	}
	unreachable := 0
	for _, b := range brokers {
		a := net.JoinHostPort(b.Host, strconv.Itoa(b.Port))
		c, err := (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", a)
		state := "reachable"
		if err != nil {
			state, unreachable = "UNREACHABLE", unreachable+1
		} else {
			_ = c.Close()
		}
		fmt.Printf("     advertised broker %d: %s, %s\n", b.ID, describe(a), state)
	}
	if unreachable > 0 {
		return fmt.Errorf("%d of %d advertised brokers are unreachable from here: the cluster advertises addresses for "+
			"another network. Consumers fetch from the advertised address, so they cannot work from this machine", unreachable, len(brokers))
	}
	for _, topic := range []string{"skin_analysis", "skin_diary", "deep_research", "skincare_cabinet", "hardware_dialogue"} {
		parts, err := conn.ReadPartitions(topic)
		if err != nil {
			fmt.Printf("     topic %-18s error: %v\n", topic, err)
			continue
		}
		fmt.Printf("     topic %-18s %d partitions\n", topic, len(parts))
	}
	fmt.Println("ok   all checks passed")
	return nil
}

func host(addr string) string {
	h, _, err := net.SplitHostPort(addr)
	if err != nil {
		return addr
	}
	return h
}

func describe(addr string) string {
	h := host(addr)
	ip := net.ParseIP(h)
	if ip == nil {
		if ips, err := net.LookupIP(h); err == nil && len(ips) > 0 {
			ip = ips[0]
		}
	}
	switch {
	case ip == nil:
		return "unresolvable host"
	case ip.IsLoopback():
		return "loopback"
	case ip.IsPrivate():
		return "private (VPC) address"
	default:
		return "public address"
	}
}
