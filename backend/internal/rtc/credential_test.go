package rtc

import (
	"context"
	"errors"
	"testing"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"mojing-backend/internal/device"
)

type staticRow struct {
	vals []any
}

func (r staticRow) Scan(dest ...any) error {
	if len(dest) != len(r.vals) {
		return errors.New("scan destination count mismatch")
	}
	for i, raw := range dest {
		target, ok := raw.(*string)
		if !ok {
			return errors.New("scan destination is not *string")
		}
		value, ok := r.vals[i].(string)
		if !ok {
			return errors.New("scan value is not string")
		}
		*target = value
	}
	return nil
}

type scriptDB struct {
	rows    []pgx.Row
	execErr error
	execs   int
}

func (s *scriptDB) QueryRow(context.Context, string, ...any) pgx.Row {
	row := s.rows[0]
	s.rows = s.rows[1:]
	return row
}

func (s *scriptDB) Exec(context.Context, string, ...any) (pgconn.CommandTag, error) {
	s.execs++
	return pgconn.CommandTag{}, s.execErr
}

type allowDevice struct{}

func (allowDevice) AuthenticateDevice(context.Context, map[string]any, device.RequestMeta) (*device.DeviceAuth, error) {
	return &device.DeviceAuth{DeviceID: "device-1", DeviceCode: "MJTEST"}, nil
}

func reusedRoomDB(execErr error) *scriptDB {
	return &scriptDB{
		execErr: execErr,
		rows: []pgx.Row{
			staticRow{vals: []any{"user-1"}},
			staticRow{vals: []any{"room-row", "room_existing", "task_existing", "user_existing", "bot_existing"}},
		},
	}
}

func TestReusedRTCTokenWriteFailureDoesNotReturnToken(t *testing.T) {
	t.Setenv("MOJING_VOLC_RTC_APP_ID", "app-test")
	t.Setenv("MOJING_VOLC_RTC_APP_KEY", "key-test")
	writeErr := errors.New("rtc token update failed")
	db := reusedRoomDB(writeErr)
	credential, err := (&Handler{pool: db, devices: allowDevice{}}).GetCredential(context.Background(), nil, device.RequestMeta{})
	if !errors.Is(err, writeErr) {
		t.Fatalf("error = %v", err)
	}
	if credential != nil {
		t.Fatal("token payload was returned after the token hash write failed")
	}
	if db.execs != 1 {
		t.Fatalf("execs = %d", db.execs)
	}
}

func TestReusedRTCTokenWriteSuccessReturnsToken(t *testing.T) {
	t.Setenv("MOJING_VOLC_RTC_APP_ID", "app-test")
	t.Setenv("MOJING_VOLC_RTC_APP_KEY", "key-test")
	db := reusedRoomDB(nil)
	credential, err := (&Handler{pool: db, devices: allowDevice{}}).GetCredential(context.Background(), nil, device.RequestMeta{})
	if err != nil {
		t.Fatal(err)
	}
	token, _ := credential["token"].(string)
	if token == "" || credential["session_reused"] != true {
		t.Fatalf("credential = %#v", credential)
	}
}
