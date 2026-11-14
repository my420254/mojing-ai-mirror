// 本文件（sse.go）实现 mojing_agent SSE（Server-Sent Events）流式响应的增量解析、转换与透传收集器。
// 核心职责：
// 1. 按标准 SSE 双换行（\n\n）切分跨 TCP 分片到达的事件块；
// 2. 解析 Mojing 协议中的文本增量（type="chunk"）、卡片事件（type="card"）与业务事件（type="business_event"）；
// 3. 将 business_event 通过外部注入的 projectCard 回调实时投影为标准 card 并改写后下发给前端；
// 4. 在首字模型（first_token_llm）与后续专家模型之间自动插入 [BREAK] 分段边界标记；
// 5. 累积完整回复文本与去重后的卡片列表，供调用方（如 chat.sendMessage）在流结束后落库持久化。
package agent

import (
	"encoding/json"
	"fmt"
	"strings"

	"mojing-backend/internal/card"
)

// sseCollector 是有状态的 SSE 事件流收集器，负责一边将事件透传写入客户端，一边累积最终落库所需的文本和卡片。
type sseCollector struct {
	// buffer 暂存尚未遇到 "\n\n" 分隔符的半包 SSE 原始文本（统一规范化 \r\n -> \n）。
	buffer strings.Builder
	// text 累积本次会话回复的完整文本（包含分段标记 [BREAK]）。
	text strings.Builder
	// lastSource 记录上一条 chunk 的来源节点（如 "first_token_llm"），用于检测模型切换边界。
	lastSource string
	// Card 记录最近一次收到的卡片对象（单卡兼容视图）。
	Card map[string]any
	// Cards 按到达顺序保存本次流产生的所有去重卡片（同一 card_id 会就地替换更新）。
	Cards []map[string]any
	// write 为向下游（如 HTTP ResponseWriter + Flusher）实时输出 SSE 字节块的回调函数，可为 nil（仅收集不透传）。
	write func([]byte) error
	// projectCard 为业务事件投影钩子：将 business_event 解析后的卡片与 eventID 持久化并返回投影后卡片。
	projectCard func(map[string]any, string) (map[string]any, error)
}

// Feed 将新读取到的流式字节片段喂入收集器，并尽可能消费所有完整的 "\n\n" SSE 事件块。
// 由于 HTTP chunk/TCP 包可能在任意字节边界切分，单次 Feed 可能产生 0 个、1 个或多个完整块。
func (c *sseCollector) Feed(chunk string) error {
	// 统一 CRLF 为 LF，确保不同 HTTP 服务器或代理输出的换行符均可正确按 "\n\n" 切块。
	c.buffer.WriteString(strings.ReplaceAll(chunk, "\r\n", "\n"))
	for {
		value := c.buffer.String()
		idx := strings.Index(value, "\n\n")
		if idx < 0 {
			// 尚未集齐完整 SSE 块，等待下一次 Feed 补充数据。
			return nil
		}
		// 切出完整块与剩余尾部，并重置 buffer 仅保留未消费的尾部。
		block := value[:idx]
		rest := value[idx+2:]
		c.buffer.Reset()
		c.buffer.WriteString(rest)
		if err := c.consumeBlock(block, true); err != nil {
			return err
		}
	}
}

// Close 在上游流读到 EOF 后调用，冲刷并消费 buffer 中可能残留的最后一块未以 "\n\n" 结尾的数据。
func (c *sseCollector) Close() error {
	if strings.TrimSpace(c.buffer.String()) != "" {
		if err := c.consumeBlock(c.buffer.String(), false); err != nil {
			return err
		}
	}
	c.buffer.Reset()
	return nil
}

// Text 返回流式过程中累积拼接的完整助手回复文本。
func (c *sseCollector) Text() string { return c.text.String() }

// consumeBlock 解析并处理单个 SSE 事件块。
// 参数：
//   - block: 单个事件块的原始文本（可能包含 event:/id:/data: 等多行）。
//   - terminated: 原块是否以 "\n\n" 结束，决定透传时是否追加 "\n\n"。
func (c *sseCollector) consumeBlock(block string, terminated bool) error {
	// 提取块内所有以 "data:" 开头的行（按 SSE 规范，多行 data 需用 "\n" 拼接）。
	var dataLines []string
	for _, line := range strings.Split(block, "\n") {
		line = strings.TrimRight(line, "\r")
		if strings.HasPrefix(line, "data:") {
			dataLines = append(dataLines, strings.TrimSpace(strings.TrimPrefix(line, "data:")))
		}
	}
	// 若是心跳注释行（如 ": keep-alive"）或无 data 行，原样透传给下游。
	if len(dataLines) == 0 {
		return c.writeBlock(block, terminated)
	}
	data := strings.Join(dataLines, "\n")

	// 分支 1：优先识别内部业务事件（type == "business_event"）。
	// Agent 产生业务事件后，需要由 Go 后端投影为前端卡片并写入 DB/任务表，再转换为标准 card 事件下发给小程序。
	var business struct {
		Type string `json:"type"`
		Data struct {
			Event map[string]any `json:"event"`
		} `json:"data"`
	}
	if json.Unmarshal([]byte(data), &business) == nil && business.Type == "business_event" {
		parsed, eventID, err := card.FromBusinessEvent(business.Data.Event)
		if err != nil {
			return err
		}
		if c.projectCard == nil {
			// 若未配置写回调（纯静默收集场景），直接跳过；若需向下游推流则必须配置投影回调。
			if c.write == nil {
				return nil
			}
			return fmt.Errorf("business event projection is not configured")
		}
		// 调用投影函数落库并拿回标准化/含服务端修订号的卡片。
		parsed, err = c.projectCard(parsed, eventID)
		if err != nil {
			return err
		}
		// 将 business_event 改写为统一前端卡片事件（node="expert"）透传给客户端。
		encoded, err := json.Marshal(map[string]any{"type": "card", "node": "expert", "data": map[string]any{"card": parsed}})
		if err != nil {
			return err
		}
		return c.writeBlock("data: "+string(encoded), true)
	}

	// 分支 2：解析常规 Mojing SSE 事件（card / chunk 等）。
	var payload struct {
		Type string `json:"type"`
		Node string `json:"node"`
		Data struct {
			Text   string         `json:"text"`
			Source string         `json:"source"`
			Card   map[string]any `json:"card"`
		} `json:"data"`
	}
	// 当事件类型为 card 且包含有效卡片数据时，更新最新 Card 并在 Cards 切片中按 card_id 去重/更新。
	if json.Unmarshal([]byte(data), &payload) == nil && payload.Type == "card" && payload.Data.Card != nil {
		c.Card = payload.Data.Card
		cardID, _ := payload.Data.Card["card_id"].(string)
		replaced := false
		if cardID != "" {
			for i, existing := range c.Cards {
				if existing["card_id"] == cardID {
					c.Cards[i] = payload.Data.Card
					replaced = true
					break
				}
			}
		}
		if !replaced {
			c.Cards = append(c.Cards, payload.Data.Card)
		}
	}
	// 当事件类型为 chunk 时，累积文本并检测首字快答模型到主回复模型的切换边界。
	if json.Unmarshal([]byte(data), &payload) == nil && payload.Type == "chunk" {
		source := strings.TrimSpace(payload.Data.Source)
		// 若上一阶段是首字模型（first_token_llm），而当前非空 chunk 来自其他模型，
		// 则插入 "[BREAK]" 分段标记并同步向前端发送一个虚拟 segment_boundary SSE 事件，便于 UI 分气泡展示。
		if c.lastSource == "first_token_llm" && source != "" && source != "first_token_llm" && payload.Data.Text != "" {
			c.text.WriteString("[BREAK]")
			if c.write != nil {
				boundary := []byte("data: {\"type\":\"chunk\",\"node\":\"segment_boundary\",\"data\":{\"text\":\"[BREAK]\",\"source\":\"hotgo\"}}\n\n")
				if err := c.write(boundary); err != nil {
					return err
				}
			}
		}
		c.text.WriteString(payload.Data.Text)
		if source != "" {
			c.lastSource = source
		}
	}
	// 默认将原始事件块原封不动透传写入下游。
	return c.writeBlock(block, terminated)
}

// writeBlock 在配置了下游写出回调时将 SSE 事件块写出；若 terminated 为 true 则补齐 "\n\n" 块结束符。
func (c *sseCollector) writeBlock(block string, terminated bool) error {
	if c.write == nil {
		return nil
	}
	suffix := ""
	if terminated {
		suffix = "\n\n"
	}
	return c.write([]byte(block + suffix))
}
