package auth

import "testing"

func TestCodeHashStable(t *testing.T) {
	got := codeHash("phone", "13800138000", "123456")
	if len(got) != 64 || codeHash("phone", "13800138000", "123456") != got {
		t.Fatalf("codeHash = %q", got)
	}
}
