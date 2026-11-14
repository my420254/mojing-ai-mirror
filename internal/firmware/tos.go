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

// firmwareStore 封装火山引擎对象存储（Volcengine TOS）的桶名与 V2 SDK 客户端实例。
type firmwareStore struct {
	// bucket 为存储固件二进制制品的 TOS Bucket 名称。
	bucket string
	// client 为线程安全的火山引擎 TOS V2 客户端。
	client *tos.ClientV2
}

// firmwareStore 惰性初始化并缓存 TOS 客户端（并发安全）。
// 若未配置 VolcTOS 固件存储环境变量则返回 FIRMWARE_STORAGE_UNCONFIGURED。
func (h *Handler) firmwareStore() (*firmwareStore, error) {
	v := h.cfg.VolcTOS
	// Fail-Fast 检查：未配置 Endpoint/Region/AK/SK/FirmwareBucket 时直接报错。
	if !v.FirmwareConfigured() {
		return nil, httpx.Internal("FIRMWARE_STORAGE_UNCONFIGURED")
	}
	// 使用 sync.Once 确保多个并发上传/下载请求仅初始化一次 TOS 客户端，避免数据竞争（Data Race）。
	h.tosOnce.Do(func() {
		client, err := tos.NewClientV2(v.Endpoint,
			tos.WithRegion(v.Region),
			tos.WithCredentials(tos.NewStaticCredentials(v.AccessKey, v.SecretKey)),
			// 继承系统 HTTP_PROXY/HTTPS_PROXY 环境变量，适配企业内网出口代理场景。
			tos.WithProxyFunc(http.ProxyFromEnvironment))
		if err != nil {
			h.tosErr = fmt.Errorf("firmware tos client: %w", err)
			return
		}
		h.tosCached = &firmwareStore{bucket: v.FirmwareBucket, client: client}
	})
	return h.tosCached, h.tosErr
}

// firmwarePresignGET 为指定 TOS 对象键生成有效期 3600 秒（1 小时）的预签名 GET 下载 URL。
func (h *Handler) firmwarePresignGET(objectKey string) (string, error) {
	store, err := h.firmwareStore()
	if err != nil {
		return "", err
	}
	// 去除对象键可能携带的前导斜杠，防止 TOS 签名 CanonicalURI 与请求路径不一致导致 403 SignatureDoesNotMatch。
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

// put 将固件二进制内容上传至 TOS 对象存储，显式指定 ContentLength 与 application/octet-stream 类型。
func (s *firmwareStore) put(ctx context.Context, objectKey string, content []byte) error {
	_, err := s.client.PutObjectV2(ctx, &tos.PutObjectV2Input{
		PutObjectBasicInput: tos.PutObjectBasicInput{
			Bucket: s.bucket, Key: objectKey, ContentLength: int64(len(content)), ContentType: "application/octet-stream",
		},
		Content: bytes.NewReader(content),
	})
	return err
}

// delete 从 TOS 删除指定对象，用于在数据库事务失败回滚时执行补偿清理（防止产生孤儿对象）。
func (s *firmwareStore) delete(ctx context.Context, objectKey string) error {
	_, err := s.client.DeleteObjectV2(ctx, &tos.DeleteObjectV2Input{Bucket: s.bucket, Key: objectKey})
	return err
}

// downloadURL 提供可自定义有效期秒数的预签名 GET URL 辅助方法。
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
