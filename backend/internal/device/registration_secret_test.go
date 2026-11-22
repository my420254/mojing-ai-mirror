package device

import (
	"testing"
)

func TestRegistrationSecretFailsClosedInProduction(t *testing.T) {
	t.Setenv("MOJING_DEVICE_REGISTRATION_SECRET", "")
	t.Setenv("MOJING_ENV", "production")
	t.Setenv("APP_ENV", "")
	err := validateRegistrationSecret(map[string]any{})
	if err == nil || err.Error() != "DEVICE_REGISTER_SECRET_UNCONFIGURED" {
		t.Fatalf("production with an empty secret returned %v", err)
	}
}

func TestRegistrationSecretRejectsMismatch(t *testing.T) {
	t.Setenv("MOJING_DEVICE_REGISTRATION_SECRET", "expected-secret")
	t.Setenv("MOJING_ENV", "dev")
	err := validateRegistrationSecret(map[string]any{"registration_secret": "other"})
	if err == nil || err.Error() != "DEVICE_REGISTER_SECRET_INVALID" {
		t.Fatalf("mismatched secret returned %v", err)
	}
	if err := validateRegistrationSecret(map[string]any{"registration_secret": "expected-secret"}); err != nil {
		t.Fatal(err)
	}
}
