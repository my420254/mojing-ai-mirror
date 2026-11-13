package media

import (
	"bytes"
	"errors"
	"io"
	"net/http"
)

const mimeSniffHeaderBytes = 512

var (
	errFileTooLarge     = errors.New("file too large")
	errUnsupportedImage = errors.New("unsupported image")
	errEmptyUpload      = errors.New("empty upload")
)

type preparedImageStream struct {
	reader        io.Reader
	contentLength int64
	mimeType      string
	extension     string
}

func prepareStreamingImageUpload(src io.Reader, declaredSize int64) (*preparedImageStream, error) {
	if declaredSize > maxAppMediaUploadBytes {
		return nil, errFileTooLarge
	}
	var sniffBuf [mimeSniffHeaderBytes]byte
	n, err := io.ReadFull(src, sniffBuf[:])
	if err != nil && !errors.Is(err, io.EOF) && !errors.Is(err, io.ErrUnexpectedEOF) {
		return nil, err
	}
	if n == 0 {
		return nil, errEmptyUpload
	}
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
		return &preparedImageStream{
			reader:        io.MultiReader(bytes.NewReader(sniffBuf[:n]), io.LimitReader(src, remaining)),
			contentLength: declaredSize,
			mimeType:      mimeType,
			extension:     extension,
		}, nil
	}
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
