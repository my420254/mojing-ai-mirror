package device

import (
	"context"
	"errors"
)

// ErrMQTTDisabled means device downlink publish is not wired in this process yet
// (HotGo's devicemqtt publisher still owns live MQTT in most deployments).
var ErrMQTTDisabled = errors.New("device mqtt disabled")

type mqttMessage struct {
	Topic   string
	QOS     byte
	Payload map[string]any
}

// publishMQTT attempts a device downlink. Today it always returns ErrMQTTDisabled
// so commands stay accepted in DB and callers receive the downlink envelope.
func publishMQTT(context.Context, mqttMessage) error {
	return ErrMQTTDisabled
}
