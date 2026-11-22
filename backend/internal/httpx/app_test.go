package httpx

import (
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
)

func appResponse(t *testing.T, data any, err error) map[string]any {
	t.Helper()
	gin.SetMode(gin.TestMode)
	engine := gin.New()
	engine.Use(Trace(slog.New(slog.DiscardHandler)))
	engine.GET("/", func(c *gin.Context) { AppJSON(c, data, err) })
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", rec.Code)
	}
	var body map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	return body
}

func TestAppJSONEnvelope(t *testing.T) {
	ok := appResponse(t, map[string]int{"n": 1}, nil)
	if ok["code"] != float64(0) || ok["message"] != "操作成功" || ok["data"] == nil || ok["traceID"] == "" {
		t.Fatalf("success = %v", ok)
	}
	if _, isNum := ok["timestamp"].(float64); !isNum {
		t.Fatalf("timestamp must be unix seconds, got %v", ok["timestamp"])
	}
	for err, code := range map[error]float64{
		NotAuthorized("AUTH_TOKEN_REQUIRED"): 61,
		NotFound("TASK_NOT_FOUND"):           65,
		Validation("bad"):                    51,
		InvalidParameter("ID_REQUIRED"):      53,
		Business("TASK_NOT_RETRYABLE"):       300,
	} {
		body := appResponse(t, nil, err)
		if body["code"] != code || body["message"] != err.Error() {
			t.Errorf("%v -> %v", err, body)
		}
		if _, has := body["data"]; has {
			t.Errorf("%v: error responses carry no data", err)
		}
	}
}

func TestAppJSONHidesUnclassifiedErrors(t *testing.T) {
	body := appResponse(t, nil, errors.New(`ERROR: relation "backend.x" does not exist (SQLSTATE 42P01)`))
	if body["code"] != float64(-1) || body["message"] != concealedMessage {
		t.Fatalf("raw error leaked: %v", body)
	}
}
