package contract

import (
	"context"
	"encoding/json"
	"log/slog"
	"os"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// Stubs 保存回放测试运行期间启动的两个本地回环模拟服务地址，
// 供被测业务模块构造下游客户端时注入（替代真实的 Python Agent 与外部内容微服务）。
type Stubs struct {
	// AgentURL 是模拟 mojing_agent 服务（/agent/ingress、/internal/tasks/*）的回环 HTTP 地址。
	AgentURL string
	// UpstreamURL 是模拟外部业务微服务（skin-analysis、skin-diary、deep-report、skin-vault、skin-photo）的回环 HTTP 地址。
	UpstreamURL string
}

// Routes 封装 ReplayRoutes 提供给各业务模块的路由挂载点与运行时依赖。
// 其中 Public 与 Authed 均挂载在 /api/mojing 前缀下，区别在于 Authed 绑定了 Bearer Token 鉴权中间件；
// API 则直接指向 /api 根分组，用于挂载不在 /api/mojing 命名空间下的特殊路由（例如 /api/v1/app-events/batch）。
type Routes struct {
	// Public 为未挂载鉴权中间件的 /api/mojing 路由组（用于登录、注册、发验证码等公开接口）。
	Public *gin.RouterGroup
	// Authed 为挂载了 authn.Require(httpx.AppJSON) 中间件的 /api/mojing 路由组。
	Authed *gin.RouterGroup
	// API 为挂载在 /api 下的基础路由组，供非 /mojing 前缀接口自行挂载及定制鉴权策略。
	API *gin.RouterGroup
	// DB 为直连测试 PostgreSQL 数据库的 pgxpool 连接池，与种子数据写入使用同一库。
	DB *pgxpool.Pool
	// Stubs 为当前回放用例隔离启动的 AgentStub 与 UpstreamStub 地址集合。
	Stubs Stubs
}

// Replay 是面向常规业务模块的便捷回放入口。
// 它读取环境变量 MOJING_TEST_DATABASE_URL 连接测试库、重置模块夹具 m.Seed、启动 AgentStub 与 UpstreamStub，
// 并使用真实的 httpx.NewEngine（含统一超时、TraceID、错误恢复中间件）与认证中间件初始化 Gin 引擎，
// 随后将模块路由挂载到已鉴权的 /api/mojing 路由组并逐条回放黄金快照，发现任何状态码或 JSON Diff 立即报错。
func Replay(t *testing.T, m Module, mount func(api *gin.RouterGroup, db *pgxpool.Pool, stubs Stubs)) {
	t.Helper()
	ReplayRoutes(t, m, func(r Routes) { mount(r.Authed, r.DB, r.Stubs) })
}

// ReplayRoutes 是通用的进程内 HTTP 契约回放夹具（Harness），适用于需要同时注册公开路由（如 auth）
// 或非 /api/mojing 前缀路由（如 behavior）的模块。
func ReplayRoutes(t *testing.T, m Module, mount func(Routes)) {
	t.Helper()
	// 未配置测试数据库 DSN 时自动跳过而非失败，保证纯单元测试环境（go test ./...）可无依赖执行。
	dsn := os.Getenv("MOJING_TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("MOJING_TEST_DATABASE_URL not set")
	}
	ctx := context.Background()
	db, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)

	// 约定各业务模块的 contract_test.go 位于 internal/<mod>/ 下，因此快照目录相对路径为 ../contract/testdata。
	recorded, err := Load(File("../contract/testdata", m.Name))
	if err != nil {
		t.Fatal(err)
	}
	// 在启动测试请求前先重置模块所需的确定性数据库夹具。
	if err := m.Seed(ctx, db); err != nil {
		t.Fatal(err)
	}
	// 为本次测试独立拉起 AgentStub 与 UpstreamStub，避免并发跑不同模块测试时端口或状态相互污染。
	agentURL, closeAgent := Serve(AgentStub())
	t.Cleanup(closeAgent)
	upstreamURL, closeUpstream := Serve(UpstreamStub())
	t.Cleanup(closeUpstream)

	// 构建与生产一致的 Gin 引擎（禁用冗余调试日志，设置 10s 请求超时），确保中间件行为纳入契约覆盖。
	gin.SetMode(gin.TestMode)
	engine, groups := httpx.NewEngine(httpx.Deps{
		Config: config.Config{HTTP: config.HTTP{RequestTimeout: 10 * time.Second}},
		Logger: slog.New(slog.DiscardHandler),
		DB:     db,
	})
	stubs := Stubs{AgentURL: agentURL, UpstreamURL: upstreamURL}
	// 传入 nil Redis 客户端使认证器回退到纯 PostgreSQL Token 校验，避免回放单测强依赖外部 Redis。
	authn := auth.NewAuthenticator(db, config.Auth{}, nil)
	mount(Routes{
		Public: groups.API.Group("/mojing"),
		Authed: groups.API.Group("/mojing", authn.Require(httpx.AppJSON)),
		API:    groups.API,
		DB:     db,
		Stubs:  stubs,
	})
	// 将组装完毕的 Gin 引擎托管到 httptest.Server，真实走 TCP/HTTP 协议栈进行端到端回放。
	baseURL, closeAPI := Serve(engine)
	t.Cleanup(closeAPI)

	client := platform.NewHTTPClient(10 * time.Second)
	for _, problem := range Check(m, recorded, func(c Case) (int, json.RawMessage, error) {
		return Do(ctx, client, baseURL, c)
	}) {
		t.Error(problem)
	}
}
