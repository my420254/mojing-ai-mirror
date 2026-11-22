// 文件定位：capture_photo 拍照指令的预签名对象存储上传协同（internal/device/capture_upload.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 负责在服务端为硬件端拍照指令（capture_photo）预生成 BOS/S3 PUT 预签名上传计划并绑定 media_assets 记录，
// 以及在硬件返回 ack_success 回执后完成媒体资产大小与上传状态终态确认。
// 通过定义 CaptureUploadPreparer 接口实现与 internal/media 模块的依赖倒置，避免包间循环引用。
package device

import (
	"context"
	"strings"

	"mojing-backend/internal/httpx"
)

// CaptureUploadPlan 描述由服务端为硬件端 capture_photo 指令签发的直传目标信息。
// 硬件收到指令后直接使用 UploadMethod（PUT）将照片字节流上传至 UploadURL，并携带 ContentType 请求头。
type CaptureUploadPlan struct {
	AssetID      string // 关联的 backend.media_assets 记录 UUID
	ObjectKey    string // 对象存储内的目标路径 Key
	UploadURL    string // 带时效签名的预签名直传 URL（含签名参数，不可持久化进静态字段）
	UploadMethod string // 上传 HTTP 方法，固定为 "PUT"
	ContentType  string // 期望的媒体 MIME 类型（如 "image/jpeg"）
}

// CaptureUploadPreparer 抽象了拍照指令所需的对象存储上传准备与回执确认能力（由 internal/media 实现并在启动时注入）。
type CaptureUploadPreparer interface {
	// UploadConfigured 报告对象存储（BOS/S3）是否已完成配置且可用。
	UploadConfigured() bool
	// PrepareCaptureUpload 创建一条新的 media_assets 待上传记录并签发首次 PUT 预签名 URL。
	PrepareCaptureUpload(ctx context.Context, userID, deviceID, commandUUID, commandID string) (*CaptureUploadPlan, error)
	// PresignCapturePut 对已存在的 objectKey 重新签发一次 PUT 预签名 URL（用于同一 command_id 幂等重试场景）。
	PresignCapturePut(objectKey, contentType string) (string, error)
	// MarkCaptureUploaded 在硬件确认上传成功后回写资产状态为已就绪并记录文件字节大小。
	MarkCaptureUploaded(ctx context.Context, commandUUID, assetID string, byteSize int64) error
}

// attachCaptureUpload 为 capture_photo 指令准备预签名上传计划，并将上传参数注入下行 MQTT 载荷 publishParams。
//
// 幂等重放安全设计：
//   - 若同一 command_id 之前已创建过关联的 result_asset_id 与 object_key（如首次 MQTT 发布失败后重试），
//     则直接复用原媒体资产并调用 PresignCapturePut 刷新预签名 URL，避免重复插入孤儿 media_assets 记录；
//   - 若尚未关联资产，则调用 PrepareCaptureUpload 新建媒体资产并将 result_type='image'、result_asset_id 回写到 device_commands。
//
// 参数：
//   - ctx: 请求上下文。
//   - recordID: backend.device_commands 主键 UUID。
//   - commandID: 业务侧幂等指令 ID。
//   - deviceID: 目标设备 UUID。
//   - userID: 发起指令的用户 UUID。
//   - publishParams: 待发布到 MQTT 下行消息 data 字段的参数映射（原地修改写入 upload_url 等字段）。
//
// 返回值：
//   - error: 存储未配置返回 httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")，其余为 DB 或签名错误。
func (h *Handler) attachCaptureUpload(ctx context.Context, recordID, commandID, deviceID, userID string, publishParams map[string]any) error {
	if h.capturePreparer == nil || !h.capturePreparer.UploadConfigured() {
		return httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")
	}

	var assetID, objectKey, mimeType string
	// 查询当前指令记录是否已绑定媒体资产（支持未发布成功的幂等指令复用已有资产与 object_key）。
	err := h.pool.QueryRow(ctx, `
		select coalesce(dc.result_asset_id::text,''), coalesce(ma.object_key,''), coalesce(ma.mime_type,'image/jpeg')
		from backend.device_commands dc
		left join backend.media_assets ma on ma.id = dc.result_asset_id and ma.deleted = false
		where dc.id = $1 and dc.deleted = false
	`, recordID).Scan(&assetID, &objectKey, &mimeType)
	if err != nil {
		return err
	}

	var plan *CaptureUploadPlan
	if strings.TrimSpace(assetID) != "" && strings.TrimSpace(objectKey) != "" {
		// 复用已有资产，仅重新签名生成新鲜的预签名 PUT URL。
		uploadURL, signErr := h.capturePreparer.PresignCapturePut(objectKey, mimeType)
		if signErr != nil {
			return signErr
		}
		if strings.TrimSpace(mimeType) == "" {
			mimeType = "image/jpeg"
		}
		plan = &CaptureUploadPlan{
			AssetID:      assetID,
			ObjectKey:    objectKey,
			UploadURL:    uploadURL,
			UploadMethod: "PUT",
			ContentType:  mimeType,
		}
	} else {
		// 首次准备：创建 media_assets 占位记录并签发上传计划。
		plan, err = h.capturePreparer.PrepareCaptureUpload(ctx, userID, deviceID, recordID, commandID)
		if err != nil {
			return err
		}
		// 将资产 ID 持久化关联到指令行，供后续状态查询与最终回执使用。
		if _, updErr := h.pool.Exec(ctx, `
			update backend.device_commands
			set result_type = 'image',
			    result_asset_id = nullif($2,'')::uuid,
			    updated_at = now()
			where id = $1 and deleted = false
		`, recordID, plan.AssetID); updErr != nil {
			return updErr
		}
	}

	// 将上传目标参数注入下行 MQTT payload["data"]，注意不修改落库的 request_params（避免签名 URL 过期污染幂等比较）。
	publishParams["upload_url"] = plan.UploadURL
	publishParams["upload_method"] = plan.UploadMethod
	publishParams["asset_id"] = plan.AssetID
	publishParams["object_key"] = plan.ObjectKey
	publishParams["content_type"] = plan.ContentType
	return nil
}

// finalizeCaptureAck 在 capture_photo 指令收到硬件 ack_success 回执后，触发媒体资产上传完成标记。
//
// 兼容硬件端回传字节数时使用 "byte_size" 或 "size" 两种字段名。
// 内部失败不阻断指令回执主流程（尽力而为标记，便于后续巡检或重试）。
//
// 参数：
//   - ctx: 请求上下文。
//   - commandUUID: backend.device_commands 主键 UUID（非业务 command_id）。
//   - result: 硬件端 MQTT response 报文中携带的 result 对象。
func (h *Handler) finalizeCaptureAck(ctx context.Context, commandUUID string, result map[string]any) {
	if h.capturePreparer == nil {
		return
	}
	assetID := reqString(result, "asset_id")
	byteSize := intField(result, "byte_size")
	if byteSize <= 0 {
		// 兼容部分硬件固件使用 "size" 上报文件大小的写法。
		byteSize = intField(result, "size")
	}
	_ = h.capturePreparer.MarkCaptureUploaded(ctx, commandUUID, assetID, byteSize)
}
