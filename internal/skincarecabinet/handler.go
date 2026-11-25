// Package skincarecabinet serves /api/mojing/skincare-cabinet against the
// skin-vault service (and skin-diary for /today).
package skincarecabinet

import (
	"bytes"
	"context"
	"encoding/base64"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"path"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/go-resty/resty/v2"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/cache"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/upstream"
)

type Handler struct {
	vault *upstream.Client
	diary *upstream.Client
	pool  *pgxpool.Pool
	cache *cache.Store
	loc   *time.Location
	// recognize uses a longer timeout than ordinary vault calls.
	recognize      *resty.Client
	agentRecognize *resty.Client
}

// WithCache 绑定 Redis 缓存存储，用于写入护肤柜后同步淘汰 Python 侧共享的三范围只读缓存键。
func (h *Handler) WithCache(store *cache.Store) *Handler {
	h.cache = store
	return h
}

func (h *Handler) invalidateUserCabinetCache(ctx context.Context, userID string) {
	if h == nil || h.cache == nil {
		return
	}
	uid := strings.TrimSpace(userID)
	if uid == "" {
		return
	}
	keys := []string{
		"mojing:cache:cabinet:v1:" + uid + ":all",
		"mojing:cache:cabinet:v1:" + uid + ":in_cabinet",
		"mojing:cache:cabinet:v1:" + uid + ":researched_not_recorded",
	}
	if err := h.cache.DeleteRawKeys(ctx, keys...); err != nil {
		slog.Warn("invalidate user cabinet cache", "err", err)
	}
}

// WithAgentBase wires local mojing_agent VLM product recognition / barcode endpoints.
func (h *Handler) WithAgentBase(agentBase string) *Handler {
	if base := strings.TrimRight(strings.TrimSpace(agentBase), "/"); base != "" {
		h.agentRecognize = resty.New().SetBaseURL(base).SetTimeout(60 * time.Second).SetResponseBodyLimit(9 << 20)
	}
	return h
}

// WithAgentAuth configures the shared internal token for mojing_agent calls.
func (h *Handler) WithAgentAuth(token string) *Handler {
	if tok := strings.TrimSpace(token); tok != "" && h.agentRecognize != nil {
		h.agentRecognize.SetAuthToken(tok).SetHeader("X-Mojing-Internal-Token", tok)
	}
	return h
}

func New(vault, diary *upstream.Client, loc *time.Location) *Handler {
	h := &Handler{vault: vault, diary: diary, loc: loc}
	if vault != nil && vault.Configured() {
		// BaseURL is private; rebuild from vault's configured client via a
		// short-lived resty pointing at the same service for multipart.
		h.recognize = resty.New().SetTimeout(180 * time.Second).SetResponseBodyLimit(9 << 20)
	}
	return h
}

// NewWithRecognizeBase wires the long-timeout recognize client explicitly.
func NewWithRecognizeBase(vault, diary *upstream.Client, loc *time.Location, vaultBase string) *Handler {
	h := New(vault, diary, loc)
	if base := strings.TrimRight(strings.TrimSpace(vaultBase), "/"); base != "" {
		h.recognize = resty.New().SetBaseURL(base).SetTimeout(180 * time.Second).SetResponseBodyLimit(9 << 20)
	}
	return h
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skincare-cabinet/products", h.list)
	g.GET("/skincare-cabinet/products/count", h.count)
	g.POST("/skincare-cabinet/products", h.create)
	g.GET("/skincare-cabinet/products/:product_id", h.detail)
	g.GET("/skincare-cabinet/products/:product_id/official-price", h.officialPrice)
	g.PATCH("/skincare-cabinet/products/:product_id", h.update)
	g.POST("/skincare-cabinet/products/:product_id/confirm", h.confirm)
	g.DELETE("/skincare-cabinet/products/:product_id", h.delete)
	g.GET("/skincare-cabinet/categories", h.categories)
	g.GET("/skincare-cabinet/today", h.today)
	g.POST("/skincare-cabinet/recognize", h.recognizeProduct)
	g.GET("/skincare-cabinet/barcode/:barcode", h.lookupBarcode)
	g.GET("/skincare-cabinet/research/:taskId/product", h.research)
}

type listQuery struct {
	Category string `form:"category"`
	Scope    string `form:"scope"`
	Limit    int    `form:"limit,default=20" binding:"min=1,max=100"`
	Offset   int    `form:"offset" binding:"min=0"`
}

type productURI struct {
	ID string `uri:"product_id" binding:"notblank"`
}

type confirmBody struct {
	UsageStatus     string `json:"usageStatus"`
	ExpectedVersion int    `json:"expectedVersion"`
}

type researchURI struct {
	TaskID string `uri:"taskId" binding:"notblank,max=255"`
}

func (h *Handler) list(c *gin.Context) {
	var q listQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		return h.listProducts(ctx, userID, q)
	})
}

func (h *Handler) listProducts(ctx context.Context, userID string, q listQuery) (*productList, error) {
	if h.pool != nil {
		local, _, err := h.localList(ctx, userID, q)
		if err != nil {
			return nil, err
		}
		if local == nil {
			return &productList{List: []*product{}, Total: 0}, nil
		}
		return local, nil
	}
	if h.vault == nil || !h.vault.Configured() {
		return &productList{List: []*product{}, Total: 0}, nil
	}
	scope := q.Scope
	if scope == "" {
		scope = "in_cabinet"
	}
	values := url.Values{"user_id": {userID}, "scope": {scope}, "limit": {strconv.Itoa(q.Limit)}, "offset": {strconv.Itoa(q.Offset)}}
	if q.Category != "" {
		values.Set("category", q.Category)
	}
	doc, err := h.call(ctx, http.MethodGet, upstream.Request{Path: "/api/v2/cabinet/products", Query: values, NotFound: notFoundProduct})
	if err != nil {
		return nil, err
	}
	data := doc
	if d := doc.Get("data"); d.IsObject() {
		data = d
	}
	items := upstream.Array(data, "products", "list")
	out := &productList{List: make([]*product, 0, len(items))}
	for _, item := range items {
		if p := productOf(item); p != nil {
			out.List = append(out.List, p)
		}
	}
	out.Total = int(data.Get("total").Int())
	if out.Total == 0 {
		out.Total = int(data.Get("count").Int())
	}
	if out.Total == 0 {
		out.Total = len(out.List)
	}
	return out, nil
}

func (h *Handler) count(c *gin.Context) {
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		page, err := h.listProducts(ctx, userID, listQuery{Limit: 100, Offset: 0})
		if err != nil {
			return nil, err
		}
		return gin.H{"count": page.Total}, nil
	})
}

func (h *Handler) detail(c *gin.Context) {
	var uri productURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		p, err := h.productByID(ctx, userID, uri.ID)
		if err != nil {
			return nil, err
		}
		return p, nil
	})
}

type officialPriceChannel struct {
	Name string `json:"name"`
	URL  string `json:"url"`
	Note string `json:"note"`
}

type officialPriceResult struct {
	ProductID      string                 `json:"productId"`
	Brand          string                 `json:"brand"`
	ProductName    string                 `json:"productName"`
	Spec           string                 `json:"spec,omitempty"`
	Currency       string                 `json:"currency"`
	ReferencePrice string                 `json:"referencePrice"`
	PriceRange     string                 `json:"priceRange"`
	Source         string                 `json:"source"`
	Channels       []officialPriceChannel `json:"channels"`
}

// officialPrice 查询指定护肤品的官方旗舰店检索链接（GET /skincare-cabinet/products/:product_id/official-price）。
func (h *Handler) officialPrice(c *gin.Context) {
	var uri productURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		p, err := h.productByID(ctx, userID, uri.ID)
		if err != nil {
			return nil, err
		}
		kw := url.QueryEscape(strings.TrimSpace(p.Brand + " " + p.ProductName + " 官方旗舰店"))
		return &officialPriceResult{
			ProductID:   p.ID,
			Brand:       p.Brand,
			ProductName: p.ProductName,
			Spec:        p.Spec,
			Currency:    "CNY",
			Source:      "official_flagship_search",
			Channels: []officialPriceChannel{
				{Name: "京东自营旗舰店", URL: "https://search.jd.com/Search?keyword=" + kw, Note: "官方自营公开检索"},
				{Name: "天猫官方旗舰店", URL: "https://s.taobao.com/search?q=" + kw, Note: "品牌旗舰店公开检索"},
			},
		}, nil
	})
}

func (h *Handler) create(c *gin.Context) {
	var body mutation
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			return h.localCreate(ctx, userID, body)
		}
		p := "/api/cabinet/products"
		if body.APIVersion == 2 {
			p = "/api/v2/cabinet/products"
		}
		doc, err := h.call(ctx, http.MethodPost, upstream.Request{
			Path: p, Body: mutationPayload(userID, body, true), NotFound: notFoundProduct,
		})
		if err != nil {
			return nil, err
		}
		return productFromDoc(doc), nil
	})
}

func (h *Handler) update(c *gin.Context) {
	var uri productURI
	var body mutation
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			updated, ok, err := h.localUpdate(ctx, userID, uri.ID, body)
			if err != nil {
				return nil, err
			}
			if !ok {
				return nil, httpx.NotFound(notFoundProduct)
			}
			return updated, nil
		}
		p := "/api/cabinet/products/{id}"
		if body.APIVersion == 2 || body.ExpectedVersion > 0 {
			if body.ExpectedVersion <= 0 {
				return nil, httpx.InvalidParameter(needRefresh)
			}
			p = "/api/v2/cabinet/products/{id}"
		}
		doc, err := h.call(ctx, http.MethodPatch, upstream.Request{
			Path: p, PathParams: map[string]string{"id": uri.ID},
			Body: mutationPayload(userID, body, false), NotFound: notFoundProduct,
		})
		if err != nil {
			return nil, err
		}
		return productFromDoc(doc), nil
	})
}

func (h *Handler) confirm(c *gin.Context) {
	var uri productURI
	var body confirmBody
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	_ = c.ShouldBindJSON(&body)
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			updated, ok, err := h.localConfirm(ctx, userID, uri.ID, body.UsageStatus, body.ExpectedVersion)
			if err != nil {
				return nil, err
			}
			if !ok {
				return nil, httpx.NotFound(notFoundProduct)
			}
			return updated, nil
		}
		payload := map[string]any{"user_id": userID}
		if body.UsageStatus != "" {
			payload["usage_status"] = body.UsageStatus
		}
		p := "/api/cabinet/products/{id}/confirm"
		if body.ExpectedVersion > 0 {
			p = "/api/v2/cabinet/products/{id}/confirm"
			payload["expected_version"] = body.ExpectedVersion
		}
		doc, err := h.call(ctx, http.MethodPost, upstream.Request{
			Path: p, PathParams: map[string]string{"id": uri.ID}, Body: payload, NotFound: notFoundProduct,
		})
		if err != nil {
			return nil, err
		}
		return productFromDoc(doc), nil
	})
}

func (h *Handler) delete(c *gin.Context) {
	var uri productURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			ok, err := h.localDelete(ctx, userID, uri.ID)
			if err != nil {
				return nil, err
			}
			if !ok {
				return nil, httpx.NotFound(notFoundProduct)
			}
			return gin.H{"deleted": true}, nil
		}
		_, err := h.call(ctx, http.MethodDelete, upstream.Request{
			Path: "/api/cabinet/products/{id}", PathParams: map[string]string{"id": uri.ID},
			Query: url.Values{"user_id": {userID}}, NotFound: notFoundProduct,
		})
		if err != nil {
			return nil, err
		}
		return gin.H{"deleted": true}, nil
	})
}

func (h *Handler) categories(c *gin.Context) {
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		counts := map[string]int{}
		var order []string
		for offset := 0; ; {
			page, err := h.listProducts(ctx, userID, listQuery{Limit: 100, Offset: offset})
			if err != nil {
				return nil, err
			}
			for _, p := range page.List {
				cat := p.Category
				if cat == "" {
					cat = "其他"
				}
				if _, ok := counts[cat]; !ok {
					order = append(order, cat)
				}
				counts[cat]++
			}
			offset += len(page.List)
			if offset >= page.Total || len(page.List) == 0 {
				break
			}
		}
		list := make([]*category, 0, len(order))
		for _, cat := range order {
			list = append(list, &category{Category: cat, Count: counts[cat]})
		}
		return gin.H{"list": list}, nil
	})
}

func (h *Handler) research(c *gin.Context) {
	var uri researchURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			return h.localProductByResearchTask(ctx, userID, uri.TaskID)
		}
		doc, err := h.call(ctx, http.MethodGet, upstream.Request{
			Path: "/api/v2/cabinet/tasks/{taskId}/product", PathParams: map[string]string{"taskId": uri.TaskID},
			Query: url.Values{"user_id": {userID}}, NotFound: "产品资料暂未同步",
		})
		if err != nil {
			return nil, err
		}
		p := productFromDoc(doc)
		if p == nil || p.ID == "" {
			return nil, httpx.InvalidParameter("产品资料暂未同步")
		}
		return p, nil
	})
}

func (h *Handler) recognizeProduct(c *gin.Context) {
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.agentRecognize == nil && h.recognize == nil {
			return nil, httpx.Business("产品识别服务暂不可用")
		}
		file, header, err := c.Request.FormFile("file")
		if err != nil {
			return nil, httpx.InvalidParameter("请上传不超过 8MB 的产品图片")
		}
		defer file.Close()
		raw, err := io.ReadAll(io.LimitReader(file, 8<<20+1))
		if err != nil {
			return nil, err
		}
		if len(raw) > 8<<20 {
			return nil, httpx.InvalidParameter("图片超过 8MB，请压缩后重试")
		}
		mime := header.Header.Get("Content-Type")
		if mime == "" || mime == "application/octet-stream" {
			mime = http.DetectContentType(raw)
		}
		switch mime {
		case "image/jpeg", "image/png", "image/webp":
		default:
			return nil, httpx.InvalidParameter("请选择 JPG、PNG 或 WebP 图片")
		}
		if h.agentRecognize != nil {
			req := h.agentRecognize.R().SetContext(ctx)
			if tid := strings.TrimSpace(platform.TraceID(ctx)); tid != "" {
				req.SetHeader("X-Trace-Id", tid)
			}
			resp, err := req.
				SetBody(map[string]any{
					"user_id":      userID,
					"image_base64": base64.StdEncoding.EncodeToString(raw),
					"mime_type":    mime,
				}).
				Post("/internal/cabinet/recognize")
			if err != nil {
				return nil, httpx.Business("识别暂未完成，请重试或点击手动录入")
			}
			doc := gjson.ParseBytes(resp.Body())
			if resp.IsError() {
				msg := strings.TrimSpace(doc.Get("msg").String())
				if msg == "" {
					msg = "未能确认产品，请重新拍摄或点击手动录入"
				}
				return nil, httpx.InvalidParameter(msg)
			}
			p := productFromDoc(doc)
			if p == nil || p.ID == "" || p.Brand == "" || p.ProductName == "" {
				return nil, httpx.InvalidParameter("未能确认产品，请重新拍摄或点击手动录入")
			}
			return p, nil
		}
		name := path.Base(header.Filename)
		if name == "." || name == "/" || name == "" {
			name = "product.jpg"
		}
		resp, err := h.recognize.R().SetContext(ctx).
			SetFormData(map[string]string{"recognitionMode": "agent", "user_id": userID}).
			SetMultipartField("image", name, mime, bytes.NewReader(raw)).
			Post("/api/v2/cabinet/recognize")
		if err != nil {
			return nil, httpx.Business("识别暂未完成，请重试或重新拍摄")
		}
		if resp.IsError() {
			return nil, httpx.InvalidParameter("识别失败，请重新拍摄")
		}
		p := productFromDoc(gjson.ParseBytes(resp.Body()))
		if p == nil || p.ID == "" || p.Brand == "" || p.ProductName == "" {
			return nil, httpx.InvalidParameter("未能确认产品，请重新拍摄")
		}
		return p, nil
	})
}

func isValidBarcode(s string) bool {
	if len(s) < 6 || len(s) > 32 {
		return false
	}
	for i := 0; i < len(s); i++ {
		b := s[i]
		if (b >= '0' && b <= '9') || (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z') || b == '-' || b == '_' {
			continue
		}
		return false
	}
	return true
}

func (h *Handler) lookupBarcode(c *gin.Context) {
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		barcode := strings.TrimSpace(c.Param("barcode"))
		if !isValidBarcode(barcode) {
			return nil, httpx.InvalidParameter("条码格式无效，请输入 6-32 位数字或字母条码")
		}
		if h.agentRecognize == nil {
			return nil, httpx.Business("条码查询服务暂不可用")
		}
		req := h.agentRecognize.R().SetContext(ctx)
		if tid := strings.TrimSpace(platform.TraceID(ctx)); tid != "" {
			req.SetHeader("X-Trace-Id", tid)
		}
		resp, err := req.
			SetBody(map[string]any{
				"user_id": userID,
				"barcode": barcode,
			}).
			Post("/internal/cabinet/barcode")
		if err != nil {
			return nil, httpx.Business("条码查询暂未完成，请重试或手动录入")
		}
		doc := gjson.ParseBytes(resp.Body())
		if resp.IsError() {
			msg := strings.TrimSpace(doc.Get("msg").String())
			if msg == "" {
				msg = "条码查询失败，请重试或手动录入"
			}
			if resp.StatusCode() < 500 {
				return nil, httpx.InvalidParameter(msg)
			}
			return nil, httpx.Business(msg)
		}
		found := doc.Get("found").Bool()
		source := strings.TrimSpace(doc.Get("source").String())
		msg := strings.TrimSpace(doc.Get("msg").String())
		var prod *product
		if found {
			prod = productOf(doc.Get("product"))
			if prod == nil || (prod.Brand == "" && prod.ProductName == "") {
				found = false
				prod = nil
			}
		}
		return map[string]any{
			"found":   found,
			"source":  source,
			"barcode": barcode,
			"product": prod,
			"message": msg,
		}, nil
	})
}

func (h *Handler) call(ctx context.Context, method string, req upstream.Request) (gjson.Result, error) {
	req.MapError = mapVaultError
	switch method {
	case http.MethodPost:
		return h.vault.Post(ctx, req)
	case http.MethodPatch:
		return h.vault.Patch(ctx, req)
	case http.MethodDelete:
		return h.vault.Delete(ctx, req)
	default:
		return h.vault.Get(ctx, req)
	}
}

func (h *Handler) productByID(ctx context.Context, userID, productID string) (*product, error) {
	if h.pool != nil {
		localP, ok, err := h.localGet(ctx, userID, productID)
		if err != nil {
			return nil, err
		}
		if !ok || localP == nil || localP.ID == "" {
			return nil, httpx.NotFound(notFoundProduct)
		}
		return localP, nil
	}
	doc, err := h.call(ctx, http.MethodGet, upstream.Request{
		Path: "/api/v2/cabinet/products/{id}", PathParams: map[string]string{"id": productID},
		Query: url.Values{"user_id": {userID}}, NotFound: notFoundProduct,
	})
	if err != nil {
		return nil, err
	}
	p := productFromDoc(doc)
	if p == nil || p.ID == "" {
		return nil, httpx.NotFound(notFoundProduct)
	}
	return p, nil
}

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if h.pool == nil && (h.vault == nil || !h.vault.Configured()) {
		if h.vault == nil {
			httpx.AppJSON(c, nil, httpx.Business("SKIN_VAULT_NOT_CONFIGURED"))
			return
		}
		httpx.AppJSON(c, nil, h.vault.NotConfigured())
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}
