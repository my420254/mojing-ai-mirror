package media

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"

	"github.com/volcengine/ve-tos-golang-sdk/v2/tos"
	"github.com/volcengine/ve-tos-golang-sdk/v2/tos/enum"

	"mojing-backend/internal/httpx"
)

// tosStore 封装火山引擎 TOS SDK 客户端及默认存储桶与下载预签名 TTL。
type tosStore struct {
	bucket string        // 目标对象存储桶（PhotoBucket）
	client *tos.ClientV2 // 线程安全的 TOS V2 客户端实例
	ttl    int           // 默认下载预签名有效期（秒）
}

// storageErr 检查火山引擎 TOS 必要配置（AK/SK/Endpoint/Region/Bucket）是否齐全。
func (h *Handler) storageErr() error {
	if h.volc.Configured() {
		return nil
	}
	return httpx.Business("MEDIA_STORAGE_UNCONFIGURED")
}

// tosClient 使用 sync.Once 并发安全地懒加载 TOS 客户端单例：
// - 继承环境变量代理设置（http.ProxyFromEnvironment）；
// - 若配置未填写或 <= 0，下载预签名默认 TTL 回落到 300 秒（5 分钟）。
func (h *Handler) tosClient() (*tosStore, error) {
	if err := h.storageErr(); err != nil {
		return nil, err
	}
	h.tosOnce.Do(func() {
		client, err := tos.NewClientV2(h.volc.Endpoint,
			tos.WithRegion(h.volc.Region),
			tos.WithCredentials(tos.NewStaticCredentials(h.volc.AccessKey, h.volc.SecretKey)),
			tos.WithProxyFunc(http.ProxyFromEnvironment))
		if err != nil {
			h.tosErr = fmt.Errorf("tos client: %w", err)
			return
		}
		ttl := h.volc.PresignTTLSeconds
		if ttl <= 0 {
			ttl = defaultDownloadPresign
		}
		h.tosCached = &tosStore{bucket: h.volc.PhotoBucket, client: client, ttl: ttl}
	})
	return h.tosCached, h.tosErr
}

// presignedURL 为指定 HTTP 方法（PUT 上传 / GET 下载）与 objectKey 生成带时效的 TOS 预签名 URL：
// - 自动剥离 objectKey 前导 '/'，避免路径双斜杠签名不匹配；
// - 当方法为 PUT 且传入 mimeType 时，将 Content-Type 纳入签名头（防止客户端上传非预期类型或出现 403 签名错误）。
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

// resolvePresignTTL 按请求方法策略收敛预签名过期时间：
// - PUT 上传链接强制封顶为 defaultUploadPresign（120s），减小写入凭证暴露窗口；
// - GET 下载链接沿用配置值（未配置时默认 300s）。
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

// Put 将已知长度的流式内容直接上传至火山引擎 TOS 指定 bucket/key。
func (s *tosStore) Put(ctx context.Context, key, mime string, length int64, body io.Reader) error {
	_, err := s.client.PutObjectV2(ctx, &tos.PutObjectV2Input{
		PutObjectBasicInput: tos.PutObjectBasicInput{
			Bucket: s.bucket, Key: key, ContentLength: length, ContentType: mime,
		},
		Content: body,
	})
	return err
}

// Delete 从火山引擎 TOS 删除指定对象（主要用于 DB 事务失败后的补偿清理）。
func (s *tosStore) Delete(ctx context.Context, key string) error {
	_, err := s.client.DeleteObjectV2(ctx, &tos.DeleteObjectV2Input{Bucket: s.bucket, Key: key})
	return err
}

// RefreshTOSURL 对指向当前存储桶的已签名（可能已过期）火山引擎 TOS URL 重新签发新鲜的 GET 预签名链接；
// 非本桶链接、普通公网链接或未配置 TOS 时原样返回。
func (h *Handler) RefreshTOSURL(rawURL string) string {
	if h == nil || !h.volc.Configured() {
		return rawURL
	}
	key := signedTOSObjectKey(rawURL)
	if key == "" {
		return rawURL
	}
	parsed, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil || !strings.HasPrefix(strings.ToLower(parsed.Host), strings.ToLower(h.volc.PhotoBucket)+".") {
		return rawURL
	}
	fresh, err := h.presignedURL(http.MethodGet, key, "")
	if err != nil || fresh == "" {
		return rawURL
	}
	return fresh
}

// Configured 报告当前媒体处理器是否已完整配置火山引擎 TOS 凭证。
func (h *Handler) Configured() bool {
	return h != nil && h.volc.Configured()
}

// Delete 供账号注销隐私清零（G-SEC-03）销毁云端 TOS 对象；若未配置 TOS 凭证则安全幂等跳过。
func (h *Handler) Delete(ctx context.Context, objectKey string) error {
	key := strings.TrimLeft(strings.TrimSpace(objectKey), "/")
	if h == nil || key == "" || !h.volc.Configured() {
		return nil
	}
	store, err := h.tosClient()
	if err != nil {
		return err
	}
	return store.Delete(ctx, key)
}
