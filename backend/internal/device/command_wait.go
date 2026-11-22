package device

import (
	"context"
	"time"
)

// subscribeCommand registers an in-process waiter channel for commandID and
// returns the channel along with an unsubscribe cleanup function.
func (h *Handler) subscribeCommand(commandID string) (<-chan struct{}, func()) {
	ch := make(chan struct{}, 1)
	if h == nil || commandID == "" {
		return ch, func() {}
	}
	h.cmdWaitMu.Lock()
	if h.cmdWaitCh == nil {
		h.cmdWaitCh = make(map[string][]chan struct{})
	}
	h.cmdWaitCh[commandID] = append(h.cmdWaitCh[commandID], ch)
	h.cmdWaitMu.Unlock()

	return ch, func() {
		h.cmdWaitMu.Lock()
		defer h.cmdWaitMu.Unlock()
		list := h.cmdWaitCh[commandID]
		for i, item := range list {
			if item == ch {
				list[i] = list[len(list)-1]
				list = list[:len(list)-1]
				break
			}
		}
		if len(list) == 0 {
			delete(h.cmdWaitCh, commandID)
		} else {
			h.cmdWaitCh[commandID] = list
		}
	}
}

// notifyCommand wakes any goroutines waiting for an update to commandID.
func (h *Handler) notifyCommand(commandID string) {
	if h == nil || commandID == "" {
		return
	}
	h.cmdWaitMu.Lock()
	list := h.cmdWaitCh[commandID]
	delete(h.cmdWaitCh, commandID)
	h.cmdWaitMu.Unlock()

	for _, ch := range list {
		select {
		case ch <- struct{}{}:
		default:
		}
	}
}

// waitCommandTick blocks until an in-process command update arrives, the
// backoff timer fires (advancing interval up to maxInterval), or ctx cancels.
func waitCommandTick(ctx context.Context, waitCh <-chan struct{}, timer *time.Timer, interval *time.Duration, maxInterval time.Duration) bool {
	select {
	case <-ctx.Done():
		return false
	case <-waitCh:
		return true
	case <-timer.C:
		if *interval < maxInterval {
			*interval += 150 * time.Millisecond
			if *interval > maxInterval {
				*interval = maxInterval
			}
		}
		timer.Reset(*interval)
		return true
	}
}
