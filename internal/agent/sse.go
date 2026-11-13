package agent

import (
	"encoding/json"
	"fmt"
	"strings"

	"mojing-backend/internal/card"
)

type sseCollector struct {
	buffer      strings.Builder
	text        strings.Builder
	lastSource  string
	Card        map[string]any
	Cards       []map[string]any
	write       func([]byte) error
	projectCard func(map[string]any, string) (map[string]any, error)
}

func (c *sseCollector) Feed(chunk string) error {
	c.buffer.WriteString(strings.ReplaceAll(chunk, "\r\n", "\n"))
	for {
		value := c.buffer.String()
		idx := strings.Index(value, "\n\n")
		if idx < 0 {
			return nil
		}
		block := value[:idx]
		rest := value[idx+2:]
		c.buffer.Reset()
		c.buffer.WriteString(rest)
		if err := c.consumeBlock(block, true); err != nil {
			return err
		}
	}
}

func (c *sseCollector) Close() error {
	if strings.TrimSpace(c.buffer.String()) != "" {
		if err := c.consumeBlock(c.buffer.String(), false); err != nil {
			return err
		}
	}
	c.buffer.Reset()
	return nil
}

func (c *sseCollector) Text() string { return c.text.String() }

func (c *sseCollector) consumeBlock(block string, terminated bool) error {
	var dataLines []string
	for _, line := range strings.Split(block, "\n") {
		line = strings.TrimRight(line, "\r")
		if strings.HasPrefix(line, "data:") {
			dataLines = append(dataLines, strings.TrimSpace(strings.TrimPrefix(line, "data:")))
		}
	}
	if len(dataLines) == 0 {
		return c.writeBlock(block, terminated)
	}
	data := strings.Join(dataLines, "\n")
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
			if c.write == nil {
				return nil
			}
			return fmt.Errorf("business event projection is not configured")
		}
		parsed, err = c.projectCard(parsed, eventID)
		if err != nil {
			return err
		}
		encoded, err := json.Marshal(map[string]any{"type": "card", "node": "expert", "data": map[string]any{"card": parsed}})
		if err != nil {
			return err
		}
		return c.writeBlock("data: "+string(encoded), true)
	}
	var payload struct {
		Type string `json:"type"`
		Node string `json:"node"`
		Data struct {
			Text   string         `json:"text"`
			Source string         `json:"source"`
			Card   map[string]any `json:"card"`
		} `json:"data"`
	}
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
	if json.Unmarshal([]byte(data), &payload) == nil && payload.Type == "chunk" {
		source := strings.TrimSpace(payload.Data.Source)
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
	return c.writeBlock(block, terminated)
}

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
