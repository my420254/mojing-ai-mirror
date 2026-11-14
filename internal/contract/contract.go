// Package contract 实现了魔镜项目在 Strangler-Fig（绞杀者模式）迁移期间的“黄金契约测试与回放套件”。
//
// 在三端架构（微信小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// mojing-backend 负责逐步承接并替换旧版 HotGo 后端的 HTTP API 路由。为确保每条路由切换流量时，
// 新老服务在相同数据库状态和上游响应下的外部行为完全一致，本包采用“录制-回放（Record-Replay）”契约机制：
//  1. 录制阶段：scripts/contract/record.sh 或 record_self.sh 先初始化确定性数据库夹具（Fixtures），
//     启动目标服务端与 Stub 上游服务，按顺序发送固定 HTTP 用例序列，并将状态码与响应 JSON 持久化到
//     internal/contract/testdata/<module>.json。
//  2. 回放阶段：各业务模块（如 internal/tasks、internal/auth 等）的 contract_test.go 调用
//     contract.Replay / contract.ReplayRoutes，在隔离测试库中重置相同夹具并启动内存 Gin 引擎，
//     逐条重放请求并与黄金快照做结构化 JSON Diff（自动屏蔽时间戳、TraceID、随机 Token 等易变字段）。
//  3. 刻意差异（Deviation）：当 mojing-backend 有意修正旧版 HotGo 的缺陷（如 Gin 参数校验或中文错误文案）
//     时，可通过 Module.Deviations 声明预期差异与原因；当前项目已推进至以 record_self.sh 录制
//     mojing-backend 自身契约作为真值基线。
package contract

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"

	"github.com/google/go-cmp/cmp"
	"github.com/google/go-cmp/cmp/cmpopts"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Case 表示契约测试中的单个 HTTP 请求用例。
// 用例按 Module.Cases 中的顺序依次执行，前序写操作产生的数据变更会直接作用于后续查询用例。
type Case struct {
	// Name 是用例名称，在报告 Diff 错配及匹配 Module.Deviations 时作为唯一键使用。
	Name string `json:"name"`
	// Method 为 HTTP 请求方法（如 "GET"、"POST"、"PATCH"、"DELETE"）。
	Method string `json:"method"`
	// Path 为包含查询参数的请求路径（如 "/api/mojing/tasks?limit=3&offset=3"）。
	Path string `json:"path"`
	// Token 指定认证凭据：可填夹具用户别名（"a"、"b"、"expired"），或填原始无效 Token 字符串；
	// 为空时不携带 Authorization 请求头，用于验证未鉴权拦截（401）。
	Token string `json:"token,omitempty"`
	// Body 为可选的 JSON 请求体字符串；非空时会自动设置 Content-Type: application/json。
	Body string `json:"body,omitempty"`
	// Ignore 列出响应 JSON 中任意层级需要忽略比对的易变字段名（如运行时生成的 UUID、JWT、
	// created_at / updated_at / status_changed_at 等由服务端时钟决定的字段）。
	Ignore []string `json:"ignore,omitempty"`
}

// Recorded 表示一条已完成录制（包含期望状态码与原始响应 JSON）的契约用例记录，
// 对应 testdata/<module>.json 数组中的单个元素。
type Recorded struct {
	Case
	// Status 为录制时服务端返回的 HTTP 状态码。
	Status int `json:"status"`
	// Response 为录制时服务端返回的原始 JSON 响应体，使用 json.RawMessage 保留精确格式与数字字面量。
	Response json.RawMessage `json:"response"`
}

// Module 表示按业务域划分的一组顺序契约用例集合。
// 每次录制或回放前都会通过 Seed 重置数据库夹具，随后顺序执行 Cases。
type Module struct {
	// Name 是模块标识名，同时决定了黄金快照文件名 testdata/<Name>.json。
	Name string
	// Seed 在用例执行前重置当前模块依赖的 PostgreSQL 测试数据，保证每次运行起始状态完全确定。
	Seed func(ctx context.Context, db *pgxpool.Pool) error
	// Cases 为有序 HTTP 请求列表；由于部分用例会修改数据库状态（如创建/删除会话、重试/取消任务），
	// 录制端与回放端必须严格按相同顺序执行。
	Cases []Case
	// Deviations 记录 mojing-backend 有意区别于 HotGo 录制结果的用例集合，键为 Case.Name。
	Deviations map[string]Deviation
}

// Deviation 描述某条用例中 mojing-backend 刻意与 HotGo 黄金录制保持差异的原因与期望响应体。
// 注意：HTTP 状态码仍要求保持一致，仅覆盖 JSON 响应体期望值。
type Deviation struct {
	// Reason 说明刻意偏离旧版行为的设计依据（便于代码评审与迁移追踪）。
	Reason string
	// Response 是 mojing-backend 应当返回的期望 JSON 字符串。
	Response string
}

// Want 返回对已录制用例 r 进行校验时期望得到的响应 JSON。
// 若模块在 Deviations 中为该用例注册了刻意差异，则优先返回 Deviation.Response，否则返回录制快照 r.Response。
func (m Module) Want(r Recorded) json.RawMessage {
	if d, ok := m.Deviations[r.Name]; ok {
		return json.RawMessage(d.Response)
	}
	return r.Response
}

// Do 构造并向 baseURL 发送单个契约请求 c，返回 HTTP 状态码与限制大小的响应体字节切片。
// 参数：
//   - ctx: 请求生命周期上下文，用于超时控制与取消传播；
//   - client: 复用的 HTTP 客户端（由调用方配置超时时间）；
//   - baseURL: 被测服务根地址（会自动去除尾部斜杠后拼接 c.Path）；
//   - c: 待执行的契约请求定义。
func Do(ctx context.Context, client *http.Client, baseURL string, c Case) (int, json.RawMessage, error) {
	var body io.Reader
	if c.Body != "" {
		body = strings.NewReader(c.Body)
	}
	req, err := http.NewRequestWithContext(ctx, c.Method, strings.TrimRight(baseURL, "/")+c.Path, body)
	if err != nil {
		return 0, nil, err
	}
	// 仅当存在请求体时附加 JSON Content-Type，以准确模拟无 Body 的 GET/POST/DELETE 请求。
	if c.Body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	// 将夹具别名（"a"/"b"/"expired"）解析为真实 Token；未匹配到的字面量原样透传以测试非法 Token。
	if token := TokenOf(c.Token); token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := client.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	// 使用 1 MiB 上限的 LimitReader 读取响应体，防止异常或死循环响应导致测试进程内存溢出（OOM）。
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	return resp.StatusCode, raw, err
}

// Serve 将任意 http.Handler 挂载到系统分配的本地回环（127.0.0.1）随机端口上，
// 返回服务根 URL 和关闭函数，供进程内契约回放与 Stub 服务启动使用。
func Serve(h http.Handler) (baseURL string, closeFn func()) {
	srv := httptest.NewServer(h)
	return srv.URL, srv.Close
}

// volatile 列出所有接口每次请求都会自然变化的全局公共响应键：
//   - timestamp: 网关/中间件生成响应时的服务端当前时间；
//   - traceID: 全链路追踪中间件为每次请求分配的唯一链路 ID。
var volatile = []string{"timestamp", "traceID"}

// Diff 对期望响应 want 与实际响应 got 做结构化 JSON 对比，并在任意嵌套层级忽略 volatile
// 以及调用方额外传入的 ignore 字段。
// 返回值为空字符串时表示两者语义完全等价；若任一方不是合法 JSON 则返回解析错误。
func Diff(want, got []byte, ignore ...string) (string, error) {
	var w, g any
	if err := decode(want, &w); err != nil {
		return "", fmt.Errorf("expected response: %w", err)
	}
	if err := decode(got, &g); err != nil {
		return "", fmt.Errorf("response is not JSON: %q", truncate(got))
	}
	// 合并全局易变键与单条用例声明的易变键，利用 cmpopts.IgnoreMapEntries 在任意深度过滤。
	skip := map[string]bool{}
	for _, k := range append(volatile, ignore...) {
		skip[k] = true
	}
	return cmp.Diff(w, g, cmpopts.IgnoreMapEntries(func(k string, _ any) bool { return skip[k] })), nil
}

// decode 使用 json.Decoder 配合 UseNumber() 将原始字节反序列化为通用 Go 值。
// UseNumber() 会把 JSON 数字保留为 json.Number 字符串而非 float64，避免大整数精度丢失以及整型与浮点误判。
func decode(raw []byte, v *any) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	return dec.Decode(v)
}

// truncate 将非 JSON 响应体截断至最多 300 字节用于错误日志展示，避免打印整页 HTML 或二进制垃圾刷屏。
func truncate(b []byte) string {
	if len(b) > 300 {
		return string(b[:300]) + "..."
	}
	return string(b)
}

// File 根据目录 dir 与模块名 module 拼出对应的黄金快照文件路径（<dir>/<module>.json）。
func File(dir, module string) string { return filepath.Join(dir, module+".json") }

// Save 将录制得到的 Recorded 切片格式化（两空格缩进并补齐末尾换行符）写入目标快照文件，
// 必要时自动创建父目录。
func Save(path string, recs []Recorded) error {
	data, err := json.MarshalIndent(recs, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, append(data, '\n'), 0o644)
}

// Load 从磁盘读取并反序列化指定的黄金快照 JSON 文件。
func Load(path string) ([]Recorded, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var recs []Recorded
	return recs, json.Unmarshal(data, &recs)
}

// Check 依次将 recorded 中的每个用例交给 answer 回调执行，并与 Module.Want(want) 及预期状态码比对。
// 函数不会在遇到第一个失败时提前中断，而是收集所有不一致项的诊断信息列表返回，方便一次排查全部差异。
func Check(m Module, recorded []Recorded, answer func(Case) (int, json.RawMessage, error)) []string {
	var problems []string
	for _, want := range recorded {
		status, got, err := answer(want.Case)
		if err != nil {
			problems = append(problems, fmt.Sprintf("%s: %v", want.Name, err))
			continue
		}
		diff, err := Diff(m.Want(want), got, want.Ignore...)
		if err != nil {
			problems = append(problems, fmt.Sprintf("%s: %v", want.Name, err))
			continue
		}
		if status != want.Status || diff != "" {
			problems = append(problems, fmt.Sprintf("%s %s %s: status %d, want %d (-want +got)\n%s",
				want.Name, want.Method, want.Path, status, want.Status, diff))
		}
	}
	return problems
}
