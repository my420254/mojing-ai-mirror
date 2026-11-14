## Agent skills

### Issue tracker

Issues and PRDs are tracked as local markdown files under `.scratch/`. See `docs/agents/issue-tracker.md`.

### Triage labels

This repo uses the default triage vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single-context domain-doc layout. See `docs/agents/domain.md`.

## Diagram and Visual Communication Guidelines

### Mermaid Generation Standards (Strict Typora & Mermaid 8.14.0+ Compatibility)
When generating Mermaid diagrams (sequenceDiagram, flowchart, stateDiagram, etc.) for documentation or user explanation:
1. **Reserved Keyword Prohibition**:
   - Never use Mermaid grammar keywords as participant/node IDs (e.g., strictly prohibit `Loop`, `End`, `Sub`, `Graph`, `State` as identifiers).
   - Use safe identifiers: `Runtime`, `App_API`, `DB`, `Worker`, `Builder`, `LLM`, etc.
2. **Parser & Editor Compatibility**:
   - Avoid unescaped parentheses `()`, Chinese full-width punctuation, or special characters directly in unquoted participant labels.
   - Use safe underscore notation (e.g., `SimpleClaw_Runtime`, `PostgreSQL_Database`) or clean quoted labels.
3. **Structured Multi-Turn Visual Architecture**:
   - Use `Note over ...` blocks to clearly demarcate conversation turns, lifecycle phases, and boundaries.
   - Explicitly separate data persistence (DB/Storage), memory execution (Runtime), and external model calls (LLM).

