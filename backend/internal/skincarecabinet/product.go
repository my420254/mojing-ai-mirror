package skincarecabinet

import (
	"cmp"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

// product 为输出给微信小程序前端的标准化护肤品数据模型（camelCase）。
// 兼容 skin_vault v1/v2 接口的字段差异，其中 BackupQuantity 使用指针区分“未设置(null)”与“0件”。
type product struct {
	ID                string           `json:"id"`                          // 产品唯一 ID
	Brand             string           `json:"brand"`                       // 品牌名称
	ProductName       string           `json:"productName"`                 // 产品名称
	Spec              string           `json:"spec,omitempty"`              // 规格（如 50ml）
	Category          string           `json:"category"`                    // 品类（如 精华、面霜）
	UsageStatus       string           `json:"usageStatus"`                 // 使用状态：using / unopened / paused / finished
	UsageStatusSource string           `json:"usageStatusSource,omitempty"` // 状态来源（如 user_confirmed / ai_inferred）
	UsageConfirmedAt  string           `json:"usageConfirmedAt,omitempty"`  // 用户确认使用状态的时间戳
	IdentityStatus    string           `json:"identityStatus,omitempty"`    // 身份确认状态（如 confirmed / candidate）
	InCabinet         bool             `json:"inCabinet"`                   // 是否已正式收入护肤柜
	BackupQuantity    *int             `json:"backupQuantity"`              // 囤货数量（指针可保留 0 与 null 语义区分）
	Version           int              `json:"version"`                     // 乐观锁版本号，用于 v2 并发更新防覆盖
	EfficacyTags      []string         `json:"efficacyTags,omitempty"`      // 功效标签列表
	CoreIngredients   []string         `json:"coreIngredients,omitempty"`   // 核心成分列表
	RiskIngredients   []map[string]any `json:"riskIngredients,omitempty"`   // 风险成分对象列表（每项至少包含 name/desc）
	CommercialImg     string           `json:"commercialImg,omitempty"`     // 商业官图 URL
	UserPhoto         string           `json:"userPhoto,omitempty"`         // 用户实拍图 URL
	OpenedDate        string           `json:"openedDate,omitempty"`        // 开封日期（YYYY-MM-DD）
	OpenedExpiry      string           `json:"openedExpiry,omitempty"`      // 开封后保质截止日期（PAO 计算结果）
	ExpirationDate    string           `json:"expirationDate,omitempty"`    // 未开封/包装标定有效期
	StorageCond       string           `json:"storageCond,omitempty"`       // 储存条件说明
	DaysUntilExpiry   int              `json:"daysUntilExpiry,omitempty"`   // 距离过期剩余天数
	CreateTime        string           `json:"createTime,omitempty"`        // 创建时间
	UpdatedAt         string           `json:"updatedAt,omitempty"`         // 最近更新时间
}

// productList 是产品分页列表接口的响应包装模型。
type productList struct {
	List  []*product `json:"list"`
	Total int        `json:"total"`
}

// category 是护肤柜品类的聚合统计项。
type category struct {
	Category string `json:"category"`
	Count    int    `json:"count"`
}

// mutation 绑定客户端创建（POST）或局部更新（PATCH）产品时提交的 JSON 负载。
type mutation struct {
	APIVersion       int              `json:"apiVersion"`       // 接口版本偏好（2 表示强制走 v2 乐观锁链路）
	ExpectedVersion  int              `json:"expectedVersion"`  // 乐观锁期望版本号（v2 更新必填 > 0）
	BackupQuantity   *int             `json:"backupQuantity"`   // 囤货数指针：nil 表示不修改，非 nil 表示显式更新
	ClearFields      []string         `json:"clearFields"`      // 需要显式置为 SQL NULL 的可选字段名（camelCase 白名单）
	ConfirmInCabinet bool             `json:"confirmInCabinet"` // 是否同时确认入柜
	Brand            string           `json:"brand"`
	ProductName      string           `json:"productName"`
	Spec             string           `json:"spec"`
	Category         string           `json:"category"`
	UsageStatus      string           `json:"usageStatus"`
	EfficacyTags     []string         `json:"efficacyTags"`
	CoreIngredients  []string         `json:"coreIngredients"`
	RiskIngredients  []map[string]any `json:"riskIngredients"`
	CommercialImg    string           `json:"commercialImg"`
	UserPhoto        string           `json:"userPhoto"`
	OpenedDate       string           `json:"openedDate"`
	OpenedExpiry     string           `json:"openedExpiry"`
	ExpirationDate   string           `json:"expirationDate"`
	StorageCond      string           `json:"storageCond"`
}

// productOf 将单条 skin_vault JSON 记录规范化转换为 *product。
// 兼容要点：
//  1. 所有字段同时支持 camelCase 与 snake_case 候选键；
//  2. BackupQuantity 显式判断 Exists() 且非 Null，保证 0 值不会被忽略为 nil；
//  3. RiskIngredients 兼容旧版纯字符串数组与新版对象数组，遇到字符串自动包装为 {"name": s, "desc": ""}。
func productOf(r gjson.Result) *product {
	if !r.IsObject() {
		return nil
	}
	p := &product{
		ID:                upstream.Text(r, "id", "product_id", "productId"),
		Brand:             upstream.Text(r, "brand"),
		ProductName:       upstream.Text(r, "productName", "product_name"),
		Spec:              upstream.Text(r, "spec", "specifications"),
		Category:          upstream.Text(r, "category"),
		UsageStatus:       upstream.Text(r, "usageStatus", "usage_status"),
		UsageStatusSource: upstream.Text(r, "usageStatusSource", "usage_status_source"),
		UsageConfirmedAt:  upstream.Text(r, "usageConfirmedAt", "usage_confirmed_at"),
		IdentityStatus:    upstream.Text(r, "identityStatus", "identity_status"),
		InCabinet:         r.Get("inCabinet").Bool() || r.Get("in_cabinet").Bool(),
		Version:           int(cmp.Or(r.Get("version").Int(), r.Get("product_version").Int())),
		EfficacyTags:      upstream.Texts(upstream.Array(r, "efficacyTags", "efficacy_tags", "core_efficacy")),
		CoreIngredients:   upstream.Texts(upstream.Array(r, "coreIngredients", "core_ingredients")),
		CommercialImg:     upstream.Text(r, "commercialImg", "commercial_img", "commercial_image"),
		UserPhoto:         upstream.Text(r, "userPhoto", "user_photo"),
		OpenedDate:        upstream.Text(r, "openedDate", "opened_date"),
		OpenedExpiry:      upstream.Text(r, "openedExpiry", "opened_expiry"),
		ExpirationDate:    upstream.Text(r, "expirationDate", "expiration_date"),
		StorageCond:       upstream.Text(r, "storageCond", "storage_conditions"),
		DaysUntilExpiry:   int(cmp.Or(r.Get("daysUntilExpiry").Int(), r.Get("days_until_expiry").Int())),
		CreateTime:        upstream.Text(r, "createTime", "created_at"),
		UpdatedAt:         upstream.Text(r, "updatedAt", "updated_at"),
	}
	// 精确保留 0 与 null 的语义差异：仅当字段存在且非 null 时构造整数指针。
	if v := r.Get("backupQuantity"); v.Exists() && v.Type != gjson.Null {
		n := int(v.Int())
		p.BackupQuantity = &n
	} else if v := r.Get("backup_quantity"); v.Exists() && v.Type != gjson.Null {
		n := int(v.Int())
		p.BackupQuantity = &n
	}
	// 风险成分异构类型强转：对象直接保留，纯字符串强转为 {name, desc} 结构，确保前端渲染契约一致。
	for _, item := range upstream.Array(r, "riskIngredients", "risk_ingredients") {
		if item.IsObject() {
			if m, ok := item.Value().(map[string]any); ok {
				p.RiskIngredients = append(p.RiskIngredients, m)
			}
			continue
		}
		if s := item.String(); s != "" {
			p.RiskIngredients = append(p.RiskIngredients, map[string]any{"name": s, "desc": ""})
		}
	}
	return p
}

// productFromDoc 从上游详情/变更接口返回体中解包出产品对象。
// 按优先顺序探测 data / product / record 包装层，均未命中时尝试将根文档直接解析为产品。
func productFromDoc(doc gjson.Result) *product {
	for _, key := range []string{"data", "product", "record"} {
		if p := productOf(doc.Get(key)); p != nil && p.ID != "" {
			return p
		}
	}
	return productOf(doc)
}

// mutationPayload 将前端提交的 camelCase mutation 请求体转换为下游 skin_vault 期望的 snake_case 载荷。
// 关键逻辑：
//  1. 仅写入非空字符串与非 nil 切片/指针，避免 PATCH 误把未传字段覆盖为空；
//  2. 遍历 m.ClearFields 白名单，将指定字段显式赋值为 nil（JSON null），支持前端主动清空日期/规格/囤货数；
//  3. v1 创建默认设置 in_cabinet=true 以保持旧版行为一致。
func mutationPayload(userID string, m mutation, create bool) map[string]any {
	body := map[string]any{"user_id": userID}
	set := func(k, v string) {
		if v != "" {
			body[k] = v
		}
	}
	set("brand", m.Brand)
	set("product_name", m.ProductName)
	set("specifications", m.Spec)
	set("category", m.Category)
	set("usage_status", m.UsageStatus)
	set("commercial_image", m.CommercialImg)
	set("user_photo", m.UserPhoto)
	set("opened_date", m.OpenedDate)
	set("opened_expiry", m.OpenedExpiry)
	set("expiration_date", m.ExpirationDate)
	set("storage_conditions", m.StorageCond)
	if m.EfficacyTags != nil {
		body["core_efficacy"] = m.EfficacyTags
	}
	if m.CoreIngredients != nil {
		body["core_ingredients"] = m.CoreIngredients
	}
	if m.RiskIngredients != nil {
		body["risk_ingredients"] = m.RiskIngredients
	}
	if m.BackupQuantity != nil {
		body["backup_quantity"] = *m.BackupQuantity
	}
	// 白名单清空机制：允许前端通过 clearFields=["openedDate", ...] 显式将可空字段抹除为 null。
	for _, f := range m.ClearFields {
		switch f {
		case "openedDate":
			body["opened_date"] = nil
		case "openedExpiry":
			body["opened_expiry"] = nil
		case "expirationDate":
			body["expiration_date"] = nil
		case "backupQuantity":
			body["backup_quantity"] = nil
		case "spec":
			body["specifications"] = nil
		}
	}
	if create && m.APIVersion != 2 {
		body["in_cabinet"] = true
	}
	if m.ExpectedVersion > 0 {
		body["expected_version"] = m.ExpectedVersion
	}
	if m.ConfirmInCabinet {
		body["confirm_in_cabinet"] = true
	}
	return body
}
