package behavior

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

const appBehaviorMaxBodyBytes int64 = 512 * 1024

// Register mounts POST /v1/app-events/batch on an authenticated /api group.
func Register(g *gin.RouterGroup, svc *Service) {
	g.Use(limitRequestBody)
	g.POST("/v1/app-events/batch", batch(svc))
}

type batchBody struct {
	Events []json.RawMessage `json:"events"`
}

func batch(svc *Service) gin.HandlerFunc {
	return func(c *gin.Context) {
		var body batchBody
		if err := c.ShouldBindJSON(&body); err != nil {
			httpx.AppJSON(c, nil, httpx.BindError(err))
			return
		}
		user := auth.Current(c)
		result, err := svc.Batch(c.Request.Context(), user.UserID, c.GetHeader("X-Trace-Id"), body.Events)
		httpx.AppJSON(c, result, err)
	}
}

func limitRequestBody(c *gin.Context) {
	limited := http.MaxBytesReader(c.Writer, c.Request.Body, appBehaviorMaxBodyBytes)
	body, err := io.ReadAll(limited)
	if err != nil {
		status := http.StatusBadRequest
		var maxBytesError *http.MaxBytesError
		if errors.As(err, &maxBytesError) {
			status = http.StatusRequestEntityTooLarge
		}
		c.AbortWithStatus(status)
		return
	}
	_ = c.Request.Body.Close()
	c.Request.Body = io.NopCloser(bytes.NewReader(body))
	c.Request.ContentLength = int64(len(body))
	c.Next()
}
