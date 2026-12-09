package skincarecabinet

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

// WithStore attaches a local PostgreSQL pool. Once attached, product reads and
// writes use backend.skincare_cabinet_products only.
func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
	return h
}

func (h *Handler) localList(ctx context.Context, userID string, q listQuery) (*productList, error) {
	scope := q.Scope
	if scope == "" {
		scope = "in_cabinet"
	}
	conds := []string{"user_id = $1::uuid", "deleted = false"}
	args := []any{userID}
	switch scope {
	case "in_cabinet":
		conds = append(conds, "in_cabinet = true")
	case "researched_not_recorded":
		conds = append(conds, "in_cabinet = false")
	}
	if cat := strings.TrimSpace(q.Category); cat != "" {
		args = append(args, cat)
		conds = append(conds, fmt.Sprintf("category = $%d", len(args)))
	}
	where := strings.Join(conds, " AND ")

	var total int
	if err := h.pool.QueryRow(ctx, "SELECT count(*) FROM backend.skincare_cabinet_products WHERE "+where, args...).Scan(&total); err != nil {
		return nil, err
	}
	if total == 0 {
		return &productList{List: []*product{}, Total: 0}, nil
	}

	limitIdx := len(args) + 1
	offsetIdx := len(args) + 2
	queryArgs := append(append([]any{}, args...), q.Limit, q.Offset)
	rows, err := h.pool.Query(ctx, fmt.Sprintf(`
		SELECT product_id, brand, product_name, spec, category,
		       usage_status, usage_status_source, identity_status,
		       in_cabinet, backup_quantity, version,
		       efficacy_tags_json::text, core_ingredients_json::text,
		       commercial_img, user_photo, payload_json::text,
		       created_at, updated_at
		FROM backend.skincare_cabinet_products
		WHERE %s
		ORDER BY updated_at DESC, created_at DESC
		LIMIT $%d OFFSET $%d`, where, limitIdx, offsetIdx), queryArgs...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	list := make([]*product, 0, q.Limit)
	for rows.Next() {
		p, err := scanProductRow(rows)
		if err != nil {
			return nil, err
		}
		h.refreshProductImages(p)
		list = append(list, p)
	}
	return &productList{List: list, Total: total}, rows.Err()
}

func (h *Handler) localGet(ctx context.Context, userID, productID string) (*product, error) {
	row := h.pool.QueryRow(ctx, `
		SELECT product_id, brand, product_name, spec, category,
		       usage_status, usage_status_source, identity_status,
		       in_cabinet, backup_quantity, version,
		       efficacy_tags_json::text, core_ingredients_json::text,
		       commercial_img, user_photo, payload_json::text,
		       created_at, updated_at
		FROM backend.skincare_cabinet_products
		WHERE product_id = $1 AND user_id = $2::uuid AND deleted = false
		LIMIT 1`, productID, userID)
	p, err := scanProductRow(row)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	h.refreshProductImages(p)
	return p, nil
}

// localProductByResearchTask resolves a chat research task to a cabinet row.
// A connected pool never asks SkinVault, including when the task or product is missing.
func (h *Handler) localProductByResearchTask(ctx context.Context, userID, taskID string) (*product, error) {
	taskID = strings.TrimSpace(taskID)
	if taskID == "" {
		return nil, httpx.NotFound(notFoundProduct)
	}
	if p, err := h.localGet(ctx, userID, taskID); err != nil {
		return nil, err
	} else if p != nil && p.ID != "" {
		return p, nil
	}

	var productID string
	err := h.pool.QueryRow(ctx, `
		SELECT COALESCE(business_ref_id, '')
		FROM agent.agent_runtime_tasks
		WHERE task_id = $1
		  AND deleted = false
		  AND (user_id::text = $2 OR tenant_key = $2)
		ORDER BY updated_at DESC
		LIMIT 1`, taskID, userID).Scan(&productID)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return nil, err
	}
	productID = strings.TrimSpace(productID)
	if productID == "" {
		err = h.pool.QueryRow(ctx, `
			SELECT product_id
			FROM backend.skincare_cabinet_products
			WHERE user_id = $2::uuid
			  AND deleted = false
			  AND (
			    payload_json->>'task_id' = $1
			    OR payload_json->>'source_task_id' = $1
			  )
			ORDER BY updated_at DESC
			LIMIT 1`, taskID, userID).Scan(&productID)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, httpx.NotFound(notFoundProduct)
		}
		if err != nil {
			return nil, err
		}
		productID = strings.TrimSpace(productID)
	}
	p, err := h.localGet(ctx, userID, productID)
	if err != nil {
		return nil, err
	}
	if p == nil || p.ID == "" {
		return nil, httpx.NotFound(notFoundProduct)
	}
	return p, nil
}

func (h *Handler) localCreate(ctx context.Context, userID string, m mutation) (*product, error) {
	productID := "prod_" + randomHex(10)
	usageStatus := strings.TrimSpace(m.UsageStatus)
	if usageStatus == "" {
		usageStatus = "using"
	}
	backupQty := 0
	if m.BackupQuantity != nil {
		backupQty = *m.BackupQuantity
	}
	efficacyJSON, _ := json.Marshal(nonNilStrings(m.EfficacyTags))
	ingredientsJSON, _ := json.Marshal(nonNilStrings(m.CoreIngredients))
	payloadJSON, _ := json.Marshal(map[string]any{
		"risk_ingredients": m.RiskIngredients,
		"opened_date":      m.OpenedDate,
		"opened_expiry":    m.OpenedExpiry,
		"expiration_date":  m.ExpirationDate,
		"storage_cond":     m.StorageCond,
	})
	row := h.pool.QueryRow(ctx, `
		INSERT INTO backend.skincare_cabinet_products (
			product_id, user_id, brand, product_name, spec, category,
			usage_status, usage_status_source, identity_status, in_cabinet,
			backup_quantity, version, efficacy_tags_json, core_ingredients_json,
			commercial_img, user_photo, payload_json
		)
		VALUES (
			$1, $2::uuid, $3, $4, $5, $6,
			$7, 'user_confirmed', 'confirmed', true,
			$8, 1, $9::jsonb, $10::jsonb,
			$11, $12, $13::jsonb
		)
		RETURNING product_id, brand, product_name, spec, category,
		          usage_status, usage_status_source, identity_status,
		          in_cabinet, backup_quantity, version,
		          efficacy_tags_json::text, core_ingredients_json::text,
		          commercial_img, user_photo, payload_json::text,
		          created_at, updated_at`,
		productID, userID, m.Brand, m.ProductName, m.Spec, m.Category,
		usageStatus, backupQty,
		string(efficacyJSON), string(ingredientsJSON),
		m.CommercialImg, m.UserPhoto, string(payloadJSON),
	)
	created, err := scanProductRow(row)
	if err == nil {
		h.invalidateUserCabinetCache(ctx, userID)
	}
	return created, err
}

func applyLocalMutationUpdate(existing *product, m mutation) {
	if m.Brand != "" {
		existing.Brand = m.Brand
	}
	if m.ProductName != "" {
		existing.ProductName = m.ProductName
	}
	if m.Spec != "" {
		existing.Spec = m.Spec
	}
	if m.Category != "" {
		existing.Category = m.Category
	}
	if m.UsageStatus != "" {
		existing.UsageStatus = m.UsageStatus
	}
	if m.BackupQuantity != nil {
		existing.BackupQuantity = m.BackupQuantity
	}
	if m.EfficacyTags != nil {
		existing.EfficacyTags = m.EfficacyTags
	}
	if m.CoreIngredients != nil {
		existing.CoreIngredients = m.CoreIngredients
	}
	if m.RiskIngredients != nil {
		existing.RiskIngredients = m.RiskIngredients
	}
	if m.CommercialImg != "" {
		existing.CommercialImg = m.CommercialImg
	}
	if m.UserPhoto != "" {
		existing.UserPhoto = m.UserPhoto
	}
	if m.OpenedDate != "" {
		existing.OpenedDate = m.OpenedDate
	}
	if m.OpenedExpiry != "" {
		existing.OpenedExpiry = m.OpenedExpiry
	}
	if m.ExpirationDate != "" {
		existing.ExpirationDate = m.ExpirationDate
	}
	if m.StorageCond != "" {
		existing.StorageCond = m.StorageCond
	}
	if m.ConfirmInCabinet {
		existing.InCabinet = true
	}
	for _, field := range m.ClearFields {
		switch field {
		case "spec":
			existing.Spec = ""
		case "backupQuantity":
			zero := 0
			existing.BackupQuantity = &zero
		case "commercialImg":
			existing.CommercialImg = ""
		case "userPhoto":
			existing.UserPhoto = ""
		case "openedDate":
			existing.OpenedDate = ""
		case "openedExpiry":
			existing.OpenedExpiry = ""
		case "expirationDate":
			existing.ExpirationDate = ""
		case "storageCond":
			existing.StorageCond = ""
		case "efficacyTags":
			existing.EfficacyTags = []string{}
		case "coreIngredients":
			existing.CoreIngredients = []string{}
		case "riskIngredients":
			existing.RiskIngredients = nil
		}
	}
}

func (h *Handler) localUpdate(ctx context.Context, userID, productID string, m mutation) (*product, error) {
	if m.APIVersion == 2 && m.ExpectedVersion <= 0 {
		return nil, httpx.InvalidParameter(needRefresh)
	}
	existing, err := h.localGet(ctx, userID, productID)
	if err != nil || existing == nil {
		return nil, err
	}
	if m.ExpectedVersion > 0 && existing.Version != m.ExpectedVersion {
		return nil, httpx.InvalidParameter(conflictVersion)
	}
	applyLocalMutationUpdate(existing, m)
	backupQty := 0
	if existing.BackupQuantity != nil {
		backupQty = *existing.BackupQuantity
	}
	efficacyJSON, _ := json.Marshal(nonNilStrings(existing.EfficacyTags))
	ingredientsJSON, _ := json.Marshal(nonNilStrings(existing.CoreIngredients))
	payloadJSON, _ := json.Marshal(map[string]any{
		"risk_ingredients": existing.RiskIngredients,
		"opened_date":      existing.OpenedDate,
		"opened_expiry":    existing.OpenedExpiry,
		"expiration_date":  existing.ExpirationDate,
		"storage_cond":     existing.StorageCond,
	})
	row := h.pool.QueryRow(ctx, `
		UPDATE backend.skincare_cabinet_products
		SET brand = $3, product_name = $4, spec = $5, category = $6,
		    usage_status = $7, in_cabinet = $8, backup_quantity = $9,
		    efficacy_tags_json = $10::jsonb, core_ingredients_json = $11::jsonb,
		    commercial_img = $12, user_photo = $13, payload_json = $14::jsonb,
		    version = version + 1, updated_at = NOW()
		WHERE product_id = $1 AND user_id = $2::uuid AND deleted = false
		  AND ($15 = 0 OR version = $15)
		RETURNING product_id, brand, product_name, spec, category,
		          usage_status, usage_status_source, identity_status,
		          in_cabinet, backup_quantity, version,
		          efficacy_tags_json::text, core_ingredients_json::text,
		          commercial_img, user_photo, payload_json::text,
		          created_at, updated_at`,
		productID, userID, existing.Brand, existing.ProductName, existing.Spec, existing.Category,
		existing.UsageStatus, existing.InCabinet, backupQty,
		string(efficacyJSON), string(ingredientsJSON),
		existing.CommercialImg, existing.UserPhoto, string(payloadJSON),
		m.ExpectedVersion,
	)
	updated, err := scanProductRow(row)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) && m.ExpectedVersion > 0 {
			return nil, httpx.InvalidParameter(conflictVersion)
		}
		return nil, err
	}
	h.invalidateUserCabinetCache(ctx, userID)
	return updated, nil
}

func (h *Handler) localConfirm(ctx context.Context, userID, productID, usageStatus string, expectedVersion int) (*product, error) {
	row := h.pool.QueryRow(ctx, `
		UPDATE backend.skincare_cabinet_products
		SET in_cabinet = true,
		    usage_status = COALESCE(NULLIF($3, ''), usage_status),
		    usage_status_source = 'user_confirmed',
		    version = version + 1,
		    updated_at = NOW()
		WHERE product_id = $1 AND user_id = $2::uuid AND deleted = false
		  AND ($4 = 0 OR version = $4)
		RETURNING product_id, brand, product_name, spec, category,
		          usage_status, usage_status_source, identity_status,
		          in_cabinet, backup_quantity, version,
		          efficacy_tags_json::text, core_ingredients_json::text,
		          commercial_img, user_photo, payload_json::text,
		          created_at, updated_at`,
		productID, userID, strings.TrimSpace(usageStatus), expectedVersion,
	)
	p, err := scanProductRow(row)
	if errors.Is(err, pgx.ErrNoRows) {
		if expectedVersion > 0 {
			if existing, getErr := h.localGet(ctx, userID, productID); getErr == nil && existing != nil {
				return nil, httpx.InvalidParameter(conflictVersion)
			}
		}
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	h.invalidateUserCabinetCache(ctx, userID)
	return p, nil
}

func (h *Handler) localDelete(ctx context.Context, userID, productID string) (bool, error) {
	tag, err := h.pool.Exec(ctx, `
		UPDATE backend.skincare_cabinet_products
		SET deleted = true, updated_at = NOW()
		WHERE product_id = $1 AND user_id = $2::uuid AND deleted = false`,
		productID, userID)
	if err != nil {
		return false, err
	}
	deleted := tag.RowsAffected() > 0
	if deleted {
		h.invalidateUserCabinetCache(ctx, userID)
	}
	return deleted, nil
}

func scanProductRow(s pgx.Row) (*product, error) {
	var (
		p                                       product
		backupQty                               int
		efficacyRaw, ingredientsRaw, payloadRaw string
		createdAt, updatedAt                    time.Time
	)
	if err := s.Scan(
		&p.ID, &p.Brand, &p.ProductName, &p.Spec, &p.Category,
		&p.UsageStatus, &p.UsageStatusSource, &p.IdentityStatus,
		&p.InCabinet, &backupQty, &p.Version,
		&efficacyRaw, &ingredientsRaw,
		&p.CommercialImg, &p.UserPhoto, &payloadRaw,
		&createdAt, &updatedAt,
	); err != nil {
		return nil, err
	}
	p.BackupQuantity = &backupQty
	if err := json.Unmarshal([]byte(efficacyRaw), &p.EfficacyTags); err != nil {
		slog.Warn("skincarecabinet invalid efficacy_tags_json", "product_id", p.ID, "err", err)
	}
	if err := json.Unmarshal([]byte(ingredientsRaw), &p.CoreIngredients); err != nil {
		slog.Warn("skincarecabinet invalid core_ingredients_json", "product_id", p.ID, "err", err)
	}
	if payload := gjson.Parse(payloadRaw); payload.IsObject() {
		p.OpenedDate = payload.Get("opened_date").String()
		p.OpenedExpiry = payload.Get("opened_expiry").String()
		p.ExpirationDate = payload.Get("expiration_date").String()
		p.StorageCond = payload.Get("storage_cond").String()
		if risk := payload.Get("risk_ingredients"); risk.IsArray() {
			if err := json.Unmarshal([]byte(risk.Raw), &p.RiskIngredients); err != nil {
				slog.Warn("skincarecabinet invalid risk_ingredients json", "product_id", p.ID, "err", err)
			}
		}
	}
	p.CreateTime = createdAt.Format(time.RFC3339)
	p.UpdatedAt = updatedAt.Format(time.RFC3339)
	return &p, nil
}

func nonNilStrings(in []string) []string {
	if in == nil {
		return []string{}
	}
	return in
}

func randomHex(nBytes int) string {
	b := make([]byte, nBytes)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}
