package skinanalysis_test

import (
	"context"
	"log/slog"
	"net/http"
	"os"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/skinanalysis"
	"mojing-backend/internal/upstream"
)

// TestMatchesHotGoRecording replays every recorded request against this
// package, with the same upstream stub, and requires the same response.
func TestMatchesHotGoRecording(t *testing.T) {
	url := os.Getenv("MOJING_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("MOJING_TEST_DATABASE_URL not set")
	}
	ctx := context.Background()
	db, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	m := contract.SkinAnalyses
	recorded, err := contract.Load(contract.File("../contract/testdata", m.Name))
	if err != nil {
		t.Fatal(err)
	}
	if err := m.Seed(ctx, db); err != nil {
		t.Fatal(err)
	}
	upstreamURL, closeUpstream := contract.Serve(contract.UpstreamStub())
	defer closeUpstream()

	gin.SetMode(gin.TestMode)
	logger := slog.New(slog.DiscardHandler)
	engine, groups := httpx.NewEngine(httpx.Deps{Config: config.Config{HTTP: config.HTTP{RequestTimeout: 10 * time.Second}}, Logger: logger, DB: db})
	processor := upstream.New("skin_processor", "SKIN_PROCESSOR", upstreamURL, 5*time.Second, logger)
	skinanalysis.New(auth.NewAuthenticator(db), processor).Register(groups.API.Group("/mojing"))
	baseURL, closeAPI := contract.Serve(engine)
	defer closeAPI()

	client := &http.Client{Timeout: 10 * time.Second}
	for _, want := range recorded {
		status, got, err := contract.Do(ctx, client, baseURL, want.Case)
		if err != nil {
			t.Fatalf("%s: %v", want.Name, err)
		}
		norm, err := contract.Normalize(want.Response)
		if err != nil {
			t.Fatalf("%s: recorded response: %v", want.Name, err)
		}
		if status != want.Status || string(got) != string(norm) {
			t.Errorf("%s %s %s\nstatus %d, want %d\n got: %s\nwant: %s", want.Name, want.Method, want.Path, status, want.Status, got, norm)
		}
	}
}
