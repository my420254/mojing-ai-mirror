package device

import (
	"context"
	"testing"
	"time"
)

func TestCommandWaitNotifyWakesImmediately(t *testing.T) {
	var h Handler // zero-value must work safely
	ch, unsub := h.subscribeCommand("cmd-1")
	defer unsub()

	timer := time.NewTimer(2 * time.Second)
	defer timer.Stop()
	interval := 150 * time.Millisecond

	go func() {
		time.Sleep(15 * time.Millisecond)
		h.notifyCommand("cmd-1")
	}()

	start := time.Now()
	ok := waitCommandTick(context.Background(), ch, timer, &interval, time.Second)
	if !ok {
		t.Fatalf("expected waitCommandTick to return true on notify")
	}
	if elapsed := time.Since(start); elapsed > 500*time.Millisecond {
		t.Fatalf("expected immediate wakeup, took %v", elapsed)
	}
}

func TestCommandWaitCancelReturnsFalse(t *testing.T) {
	h := NewHandler(nil)
	ch, unsub := h.subscribeCommand("cmd-2")
	defer unsub()

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	timer := time.NewTimer(time.Second)
	defer timer.Stop()
	interval := 150 * time.Millisecond
	if waitCommandTick(ctx, ch, timer, &interval, time.Second) {
		t.Fatalf("expected waitCommandTick to return false when context is canceled")
	}
}
