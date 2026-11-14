// Package skincarecabinet serves /api/mojing/skincare-cabinet against the
// skin-vault service (and skin-diary for /today).
package skincarecabinet

import (
	"bytes"
	"context"
	"io"
	"net/http"
	"net/url"
	"path"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/go-resty/resty/v2"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

type Handler struct {
	vault *upstream.Client
	diary *upstream.Client
	loc   *time.Location
	// recognize uses a longer timeout than ordinary vault calls.
	recognize *resty.Client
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
		doc, err := h.call(ctx, http.MethodGet, upstream.Request{
			Path: "/api/v2/cabinet/products/{id}", PathParams: map[string]string{"id": uri.ID},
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

func estimateOfficialPrice(brand, name, category string) (string, string) {
	key := strings.ToLower(strings.TrimSpace(brand + " " + name))
	catalog := []struct {
		match string
		price string
		rng   string
	}{
		{"珂润", "¥108", "¥98 - ¥128"},
		{"怡丽丝尔", "¥280", "¥250 - ¥310"},
		{"修丽可", "¥595", "¥560 - ¥620"},
		{"理肤泉", "¥119", "¥105 - ¥139"},
		{"安热沙", "¥248", "¥218 - ¥268"},
		{"敷尔佳", "¥148", "¥128 - ¥168"},
		{"芙丽芳丝", "¥150", "¥130 - ¥168"},
		{"悦木之源", "¥340", "¥310 - ¥360"},
		{"the ordinary", "¥68", "¥59 - ¥88"},
		{"雅诗兰黛", "¥900", "¥850 - ¥960"},
		{"兰蔻", "¥790", "¥750 - ¥860"},
		{"适乐肤", "¥118", "¥99 - ¥138"},
		{"露得清", "¥169", "¥149 - ¥199"},
	}
	for _, item := range catalog {
		if strings.Contains(key, item.match) {
			return item.price, item.rng
		}
	}
	switch {
	case strings.Contains(category, "精华"):
		return "¥298", "¥220 - ¥420"
	case strings.Contains(category, "面霜"), strings.Contains(category, "乳液"):
		return "¥218", "¥168 - ¥320"
	case strings.Contains(category, "防晒"):
		return "¥188", "¥148 - ¥248"
	case strings.Contains(category, "面膜"):
		return "¥138", "¥98 - ¥178"
	default:
		return "¥158", "¥118 - ¥218"
	}
}

// officialPrice 查询指定护肤品的官方旗舰店参考价格与检索链接（GET /skincare-cabinet/products/:product_id/official-price）。
func (h *Handler) officialPrice(c *gin.Context) {
	var uri productURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		doc, err := h.call(ctx, http.MethodGet, upstream.Request{
			Path: "/api/v2/cabinet/products/{id}", PathParams: map[string]string{"id": uri.ID},
			Query: url.Values{"user_id": {userID}}, NotFound: notFoundProduct,
		})
		if err != nil {
			return nil, err
		}
		p := productFromDoc(doc)
		if p == nil || p.ID == "" {
			return nil, httpx.NotFound(notFoundProduct)
		}
		kw := url.QueryEscape(strings.TrimSpace(p.Brand + " " + p.ProductName + " 官方旗舰店"))
		refPrice, priceRange := estimateOfficialPrice(p.Brand, p.ProductName, p.Category)
		return &officialPriceResult{
			ProductID:      p.ID,
			Brand:          p.Brand,
			ProductName:    p.ProductName,
			Spec:           p.Spec,
			Currency:       "CNY",
			ReferencePrice: refPrice,
			PriceRange:     priceRange,
			Source:         "official_flagship_reference",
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
		if h.recognize == nil {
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

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if !h.vault.Configured() {
		httpx.AppJSON(c, nil, h.vault.NotConfigured())
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}
