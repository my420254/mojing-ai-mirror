// Package migrations embeds the versioned SQL files so the migrate binary and
// the image always ship the same schema history.
package migrations

import "embed"

//go:embed *.sql
var FS embed.FS

//go:embed bootstrap/agent_schema_baseline.sql
var AgentBaselineSQL string
