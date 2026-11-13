package skincarecabinet

import (
	"cmp"

	"github.com/tidwall/gjson"

	"mojing-backend/internal/upstream"
)

type product struct {
	ID                string           `json:"id"`
	Brand             string           `json:"brand"`
	ProductName       string           `json:"productName"`
	Spec              string           `json:"spec,omitempty"`
	Category          string           `json:"category"`
	UsageStatus       string           `json:"usageStatus"`
	UsageStatusSource string           `json:"usageStatusSource,omitempty"`
	UsageConfirmedAt  string           `json:"usageConfirmedAt,omitempty"`
	IdentityStatus    string           `json:"identityStatus,omitempty"`
	InCabinet         bool             `json:"inCabinet"`
	BackupQuantity    *int             `json:"backupQuantity"`
	Version           int              `json:"version"`
	EfficacyTags      []string         `json:"efficacyTags,omitempty"`
	CoreIngredients   []string         `json:"coreIngredients,omitempty"`
	RiskIngredients   []map[string]any `json:"riskIngredients,omitempty"`
	CommercialImg     string           `json:"commercialImg,omitempty"`
	UserPhoto         string           `json:"userPhoto,omitempty"`
	OpenedDate        string           `json:"openedDate,omitempty"`
	OpenedExpiry      string           `json:"openedExpiry,omitempty"`
	ExpirationDate    string           `json:"expirationDate,omitempty"`
	StorageCond       string           `json:"storageCond,omitempty"`
	DaysUntilExpiry   int              `json:"daysUntilExpiry,omitempty"`
	CreateTime        string           `json:"createTime,omitempty"`
	UpdatedAt         string           `json:"updatedAt,omitempty"`
}

type productList struct {
	List  []*product `json:"list"`
	Total int        `json:"total"`
}

type category struct {
	Category string `json:"category"`
	Count    int    `json:"count"`
}

type mutation struct {
	APIVersion       int              `json:"apiVersion"`
	ExpectedVersion  int              `json:"expectedVersion"`
	BackupQuantity   *int             `json:"backupQuantity"`
	ClearFields      []string         `json:"clearFields"`
	ConfirmInCabinet bool             `json:"confirmInCabinet"`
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
	if v := r.Get("backupQuantity"); v.Exists() && v.Type != gjson.Null {
		n := int(v.Int())
		p.BackupQuantity = &n
	} else if v := r.Get("backup_quantity"); v.Exists() && v.Type != gjson.Null {
		n := int(v.Int())
		p.BackupQuantity = &n
	}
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

func productFromDoc(doc gjson.Result) *product {
	for _, key := range []string{"data", "product", "record"} {
		if p := productOf(doc.Get(key)); p != nil && p.ID != "" {
			return p
		}
	}
	return productOf(doc)
}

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
