package media

import (
	"bytes"
	"errors"
	"io"
	"net/http"
)

// mimeSniffHeaderBytes 为 Go 标准库 http.DetectContentType 所需的魔数探测头部最大字节数（512B）。
const mimeSniffHeaderBytes = 512

// 上传流前置校验的内部哨兵错误，由上层 mapUploadPrepareErr 映射为标准业务错误码。
var (
	errFileTooLarge     = errors.New("file too large")
	errUnsupportedImage = errors.New("unsupported image")
	errEmptyUpload      = errors.New("empty upload")
)

// preparedImageStream 封装经过头部魔数嗅探与字节边界保护后的图片上传流及元信息。
type preparedImageStream struct {
	reader        io.Reader // 拼接了已读 512B 头部与剩余流的可供 TOS PutObjectV2 顺序读取的组合流
	contentLength int64     // 精确字节长度（用于 TOS PutObjectV2 的 ContentLength）
	mimeType      string    // 基于真实文件头魔数嗅探出的 MIME（image/jpeg | image/png | image/webp）
	extension     string    // 对应的规范化文件扩展名（.jpg | .png | .webp）
}

// prepareStreamingImageUpload 对上传图片流执行零全量缓冲（当 declaredSize>0 时）或有界读取的安全预处理：
//  1. 若 multipart 声明的 declaredSize 已经超过 maxAppMediaUploadBytes（5 MiB），立即拒绝（Fast-Fail）；
//  2. 仅读取前 512 字节用于 http.DetectContentType 魔数校验（防止客户端伪造扩展名或 Content-Type 上传木马/脚本）；
//  3. 当 declaredSize > 0 时：通过 io.MultiReader(前512B, io.LimitReader(src, remaining)) 构造精确长度的流式 Reader，
//     避免将 5 MiB 图片整个读入堆内存，大幅降低高并发上传场景下的 GC 与内存压力；
//  4. 当 declaredSize <= 0（如流式分块传输未知总长）时：最多读取 maxAppMediaUploadBytes - n + 1 字节，
//     既能精准探测是否超限（多读 1 字节哨兵），又能彻底杜绝恶意大流导致的 OOM。
func prepareStreamingImageUpload(src io.Reader, declaredSize int64) (*preparedImageStream, error) {
	if declaredSize > maxAppMediaUploadBytes {
		return nil, errFileTooLarge
	}
	var sniffBuf [mimeSniffHeaderBytes]byte
	// io.ReadFull 在文件小于 512 字节时会返回 io.ErrUnexpectedEOF，空文件返回 io.EOF，均属合法边界
	n, err := io.ReadFull(src, sniffBuf[:])
	if err != nil && !errors.Is(err, io.EOF) && !errors.Is(err, io.ErrUnexpectedEOF) {
		return nil, err
	}
	if n == 0 {
		return nil, errEmptyUpload
	}
	// 根据文件二进制魔数判定真实图片格式，不信任外部传入的 Content-Type
	mimeType := http.DetectContentType(sniffBuf[:n])
	extension := ""
	switch mimeType {
	case "image/jpeg":
		extension = ".jpg"
	case "image/png":
		extension = ".png"
	case "image/webp":
		extension = ".webp"
	default:
		return nil, errUnsupportedImage
	}
	if declaredSize > 0 {
		remaining := declaredSize - int64(n)
		if remaining < 0 {
			remaining = 0
		}
		// 将嗅探消费掉的 sniffBuf[:n] 与受 LimitReader 约束的剩余流重新拼接，实现真正的流式透传
		return &preparedImageStream{
			reader:        io.MultiReader(bytes.NewReader(sniffBuf[:n]), io.LimitReader(src, remaining)),
			contentLength: declaredSize,
			mimeType:      mimeType,
			extension:     extension,
		}, nil
	}
	// 未知总长度分支：多读 1 字节作为超限检测哨兵，防止无限读取打爆内存
	rest, err := io.ReadAll(io.LimitReader(src, maxAppMediaUploadBytes-int64(n)+1))
	if err != nil {
		return nil, err
	}
	total := int64(n) + int64(len(rest))
	if total > maxAppMediaUploadBytes {
		return nil, errFileTooLarge
	}
	return &preparedImageStream{
		reader:        io.MultiReader(bytes.NewReader(sniffBuf[:n]), bytes.NewReader(rest)),
		contentLength: total,
		mimeType:      mimeType,
		extension:     extension,
	}, nil
}
