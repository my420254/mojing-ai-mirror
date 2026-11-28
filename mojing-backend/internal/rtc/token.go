package rtc

import (
	"bytes"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"math"
	"time"
)

// generatePermanentRTCToken 按照火山引擎 RTC AccessToken "001" 二进制协议格式本地签发房间鉴权 Token。
//
// 协议格式（Little-Endian 小端序编码）：
//  1. `msg` = Nonce(int32) || IssuedAt(int32) || ExpireAt(int32=0 永久) ||
//     LenPrefixed(roomID) || LenPrefixed(userID) ||
//     PrivilegesMap(len=5, key 0..4 -> expireAt=0)
//  2. `signature` = HMAC-SHA256(appKey, msg)
//  3. `content` = LenPrefixed(msg) || LenPrefixed(signature)
//  4. 最终 Token = `"001" + appID + Base64(content)`
//
// 注意：所有整数及长度前缀均为小端序（binary.LittleEndian），长度前缀为 int16；
// 权限表 keys 0..4 对应火山 RTC 的 PublishAudio/PublishVideo/PublishData/SubscribeAudio/SubscribeVideo 全权限。
func generatePermanentRTCToken(appID, appKey, roomID, userID string) (string, error) {
	// 强校验四要素非空，防止签出无法被火山 RTC 服务端验签通过的残缺 Token。
	if appID == "" || appKey == "" || roomID == "" || userID == "" {
		return "", errors.New("VOLC_RTC_TOKEN_CONFIG_INCOMPLETE")
	}
	// 当前 Unix 秒级时间戳作为签发时间。
	issuedAt := int32(time.Now().Unix())
	// expireAt 设为 0 表示按房间显式退出（explicit_leave）控制生命周期，不设置固定到期时间。
	const expireAt int32 = 0
	// 使用密码学随机数生成 32 位 Nonce，避免并发请求同一秒内签出完全相同的 Token。
	nonce := randomInt32()
	msg := &bytes.Buffer{}
	putInt32(msg, nonce)
	putInt32(msg, issuedAt)
	putInt32(msg, expireAt)
	putString(msg, roomID)
	putString(msg, userID)
	// 按固定顺序写入 5 项媒体发布/订阅权限及其过期时间戳（均为 0）。
	putIntMap(msg, map[int16]int32{0: expireAt, 1: expireAt, 2: expireAt, 3: expireAt, 4: expireAt})
	// 使用火山 RTC AppKey 对序列化后的 msg 字节流计算 HMAC-SHA256 签名。
	signature := hmacSHA256([]byte(appKey), msg.Bytes())
	content := &bytes.Buffer{}
	putBytes(content, msg.Bytes())
	putBytes(content, signature)
	// 拼接协议版本号前缀 "001"、AppID 与标准 Base64 编码体。
	return "001" + appID + base64.StdEncoding.EncodeToString(content.Bytes()), nil
}

// putInt32 以小端序向缓冲区写入一个 32 位有符号整数。
func putInt32(buf *bytes.Buffer, value int32) { _ = binary.Write(buf, binary.LittleEndian, value) }

// putInt16 以小端序向缓冲区写入一个 16 位有符号整数。
func putInt16(buf *bytes.Buffer, value int16) { _ = binary.Write(buf, binary.LittleEndian, value) }

// putBytes 写入"2字节小端长度前缀 + 原始字节切片"；超出 int16 上限（32767 字节）时执行截断防溢出。
func putBytes(buf *bytes.Buffer, value []byte) {
	if len(value) > math.MaxInt16 {
		value = value[:math.MaxInt16]
	}
	putInt16(buf, int16(len(value)))
	_, _ = buf.Write(value)
}

// putString 将字符串转换为 UTF-8 字节后按长度前缀格式写入缓冲区。
func putString(buf *bytes.Buffer, value string) { putBytes(buf, []byte(value)) }

// putIntMap 按确定性键顺序（0..4）序列化 int16->int32 权限映射表，保证签名输入字节序稳定可复现。
func putIntMap(buf *bytes.Buffer, values map[int16]int32) {
	keys := []int16{0, 1, 2, 3, 4}
	putInt16(buf, int16(len(values)))
	for _, key := range keys {
		if value, ok := values[key]; ok {
			putInt16(buf, key)
			putInt32(buf, value)
		}
	}
}

// randomInt32 优先从 crypto/rand 读取 4 字节真随机数转为 int32；极端熵池异常时回退为纳秒时间戳。
func randomInt32() int32 {
	var raw [4]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return int32(time.Now().UnixNano())
	}
	return int32(binary.LittleEndian.Uint32(raw[:]))
}

// hmacSHA256 计算给定 key 与 data 的 HMAC-SHA256 原始二进制摘要（32 字节）。
func hmacSHA256(key, data []byte) []byte {
	mac := hmac.New(sha256.New, key)
	_, _ = mac.Write(data)
	return mac.Sum(nil)
}
