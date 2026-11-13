package media

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"strings"

	"github.com/volcengine/ve-tos-golang-sdk/v2/tos"
	"github.com/volcengine/ve-tos-golang-sdk/v2/tos/enum"

	"mojing-backend/internal/httpx"
)

type tosStore struct {
	bucket string
	client *tos.ClientV2
	ttl    int
}

func (h *Handler) storageErr() error {
	if h.volc.Configured() {
		return nil
	}
	return httpx.Business("MEDIA_STORAGE_UNCONFIGURED")
}

func (h *Handler) tosClient() (*tosStore, error) {
	if err := h.storageErr(); err != nil {
		return nil, err
	}
	client, err := tos.NewClientV2(h.volc.Endpoint,
		tos.WithRegion(h.volc.Region),
		tos.WithCredentials(tos.NewStaticCredentials(h.volc.AccessKey, h.volc.SecretKey)))
	if err != nil {
		return nil, fmt.Errorf("tos client: %w", err)
	}
	ttl := h.volc.PresignTTLSeconds
	if ttl <= 0 {
		ttl = defaultDownloadPresign
	}
	return &tosStore{bucket: h.volc.PhotoBucket, client: client, ttl: ttl}, nil
}

func (h *Handler) presignedURL(method, objectKey, mimeType string) (string, error) {
	store, err := h.tosClient()
	if err != nil {
		return "", err
	}
	ttl := resolvePresignTTL(method, store.ttl)
	input := &tos.PreSignedURLInput{
		HTTPMethod: enum.HttpMethodType(method),
		Bucket:     store.bucket,
		Key:        strings.TrimLeft(objectKey, "/"),
		Expires:    int64(ttl),
	}
	if method == http.MethodPut && mimeType != "" {
		input.Header = map[string]string{"Content-Type": mimeType}
	}
	result, err := store.client.PreSignedURL(input)
	if err != nil {
		return "", httpx.Internal("MEDIA_PRESIGN_FAILED")
	}
	return result.SignedUrl, nil
}

func resolvePresignTTL(method string, configured int) int {
	if method == http.MethodPut {
		if configured > 0 && configured < defaultUploadPresign {
			return configured
		}
		return defaultUploadPresign
	}
	if configured <= 0 {
		return defaultDownloadPresign
	}
	return configured
}

func (s *tosStore) Put(ctx context.Context, key, mime string, length int64, body io.Reader) error {
	_, err := s.client.PutObjectV2(ctx, &tos.PutObjectV2Input{
		PutObjectBasicInput: tos.PutObjectBasicInput{
			Bucket: s.bucket, Key: key, ContentLength: length, ContentType: mime,
		},
		Content: body,
	})
	return err
}

func (s *tosStore) Delete(ctx context.Context, key string) error {
	_, err := s.client.DeleteObjectV2(ctx, &tos.DeleteObjectV2Input{Bucket: s.bucket, Key: key})
	return err
}
