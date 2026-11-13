package firmware

import (
	"bytes"
	"context"
	"fmt"
	"net/http"
	"strings"

	"github.com/volcengine/ve-tos-golang-sdk/v2/tos"
	"github.com/volcengine/ve-tos-golang-sdk/v2/tos/enum"

	"mojing-backend/internal/httpx"
)

type firmwareStore struct {
	bucket string
	client *tos.ClientV2
}

func (h *Handler) firmwareStore() (*firmwareStore, error) {
	v := h.cfg.VolcTOS
	if !v.FirmwareConfigured() {
		return nil, httpx.Internal("FIRMWARE_STORAGE_UNCONFIGURED")
	}
	client, err := tos.NewClientV2(v.Endpoint,
		tos.WithRegion(v.Region),
		tos.WithCredentials(tos.NewStaticCredentials(v.AccessKey, v.SecretKey)))
	if err != nil {
		return nil, fmt.Errorf("firmware tos client: %w", err)
	}
	return &firmwareStore{bucket: v.FirmwareBucket, client: client}, nil
}

func (h *Handler) firmwarePresignGET(objectKey string) (string, error) {
	store, err := h.firmwareStore()
	if err != nil {
		return "", err
	}
	out, err := store.client.PreSignedURL(&tos.PreSignedURLInput{
		HTTPMethod: enum.HttpMethodType(http.MethodGet),
		Bucket:     store.bucket,
		Key:        strings.TrimLeft(objectKey, "/"),
		Expires:    3600,
	})
	if err != nil {
		return "", httpx.Internal("FIRMWARE_PRESIGN_FAILED")
	}
	return out.SignedUrl, nil
}

func (s *firmwareStore) put(ctx context.Context, objectKey string, content []byte) error {
	_, err := s.client.PutObjectV2(ctx, &tos.PutObjectV2Input{
		PutObjectBasicInput: tos.PutObjectBasicInput{
			Bucket: s.bucket, Key: objectKey, ContentLength: int64(len(content)), ContentType: "application/octet-stream",
		},
		Content: bytes.NewReader(content),
	})
	return err
}

func (s *firmwareStore) delete(ctx context.Context, objectKey string) error {
	_, err := s.client.DeleteObjectV2(ctx, &tos.DeleteObjectV2Input{Bucket: s.bucket, Key: objectKey})
	return err
}

func (s *firmwareStore) downloadURL(objectKey string, expires int64) (string, error) {
	out, err := s.client.PreSignedURL(&tos.PreSignedURLInput{
		HTTPMethod: enum.HttpMethodType(http.MethodGet),
		Bucket:     s.bucket,
		Key:        strings.TrimLeft(objectKey, "/"),
		Expires:    expires,
	})
	if err != nil {
		return "", err
	}
	return out.SignedUrl, nil
}
