// Package inference speaks the CPA Responses stream.
// It never follows redirects, runs tools or reissues a failed request.
package inference

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"

	"fleet/internal/jsoncheck"
)

const MaxText = 1 << 20

type Config struct {
	Tools       []Tool `json:"tools,omitempty"`
	Environment string `json:"environmentId"`
	Generation  int    `json:"generation"`
	Pool        string `json:"pool"`
	Address     string `json:"address"`
	Model       string `json:"model"`
	KeyFile     string `json:"keyFile"`
}

type Message struct {
	Role string `json:"role"`
	Text string `json:"text"`
}

type Response struct {
	ID, Model, Text string
	Call            *Call
	Items           []json.RawMessage
}
type Client struct {
	config Config
	key    string
}

var invalid = errors.New("invalid inference configuration")
var uncertain = errors.New("inference unconfirmed")
var modelName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,95}$`)
var dateSuffix = regexp.MustCompile(`^-[0-9]{4}-[0-9]{2}-[0-9]{2}$`)
var tailscale = netip.MustParsePrefix("100.64.0.0/10")

func (c Config) Valid() bool {
	addr, err := netip.ParseAddrPort(c.Address)
	ip := addr.Addr()
	return err == nil && ip.Zone() == "" && addr.Port() != 0 && (ip.IsLoopback() || tailscale.Contains(ip)) &&
		modelName.MatchString(c.Model) && filepath.IsAbs(c.KeyFile) && c.validTools()
}

func Open(c Config) (*Client, error) {
	if !c.Valid() {
		return nil, invalid
	}
	real, err := filepath.EvalSymlinks(c.KeyFile)
	if err != nil || real != c.KeyFile {
		return nil, invalid
	}
	info, err := os.Lstat(real)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) || info.Size() > 4096 {
		return nil, invalid
	}
	b, err := os.ReadFile(real)
	key := strings.TrimSpace(string(b))
	if err != nil || len(key) == 0 || strings.IndexFunc(key, func(r rune) bool { return r < 33 || r > 126 }) >= 0 {
		return nil, invalid
	}
	return &Client{c, key}, nil
}

func (c *Client) Run(ctx context.Context, history []Message) (Response, error) {
	return c.Step(ctx, history, "", nil, false)
}

func (c *Client) Step(ctx context.Context, history []Message, thread string, previous []json.RawMessage, allow bool) (Response, error) {
	input := make([]any, 0, len(history)+len(previous))
	for _, m := range history {
		kind := "input_text"
		if m.Role == "assistant" {
			kind = "output_text"
		}
		input = append(input, map[string]any{"role": m.Role, "content": []any{map[string]string{"type": kind, "text": m.Text}}})
	}
	for _, item := range previous {
		input = append(input, item)
	}
	body := map[string]any{"model": c.config.Model, "stream": true, "store": false, "input": input}
	if tools := c.config.ForThread(thread); allow && len(tools) > 0 {
		defs := make([]any, 0, len(tools))
		for _, t := range tools {
			defs = append(defs, t.schema())
		}
		body["tools"] = defs
		body["parallel_tool_calls"] = false
		body["include"] = []string{"reasoning.encrypted_content"}
	}
	payload, err := json.Marshal(body)
	if err != nil {
		return Response{}, uncertain
	}
	req, err := http.NewRequestWithContext(ctx, "POST", "http://"+c.config.Address+"/v1/responses", bytes.NewReader(payload))
	if err != nil {
		return Response{}, uncertain
	}
	req.Header.Set("Authorization", "Bearer "+c.key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "text/event-stream")
	client := http.Client{Timeout: 5 * time.Minute, Transport: &http.Transport{DisableKeepAlives: true, DisableCompression: true},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Do(req)
	if err != nil {
		return Response{}, uncertain
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return Response{}, uncertain
	}
	return parseStream(res.Body, c.config.Model, allow && len(c.config.ForThread(thread)) > 0)
}

type event struct {
	Type      string
	Delta     string
	ItemID    string `json:"item_id"`
	Arguments string
	Response  struct {
		ID, Model, Status string
		Output            []json.RawMessage
	}
}

type outputItem struct {
	Call
	ItemID             string `json:"id"`
	Type, Role, Status string
	Content            []struct{ Type, Text string }
}

func readStream(body io.Reader, model string) (Response, error) {
	return parseStream(body, model, false)
}
func parseStream(body io.Reader, model string, allow bool) (Response, error) {
	scan := bufio.NewScanner(io.LimitReader(body, 16<<20))
	scan.Buffer(nil, 8<<20)
	var deltas, final strings.Builder
	var id string
	var args strings.Builder
	var argItem, completeArgs string
	for scan.Scan() {
		line := scan.Bytes()
		if !bytes.HasPrefix(line, []byte("data:")) {
			continue
		}
		data := bytes.TrimSpace(line[5:])
		var ev event
		if !jsoncheck.Unique(data) || json.Unmarshal(data, &ev) != nil {
			return Response{}, uncertain
		}
		switch ev.Type {
		case "response.created", "response.in_progress":
			if ev.Response.ID == "" || id != "" && ev.Response.ID != id {
				return Response{}, uncertain
			}
			id = ev.Response.ID
		case "response.output_text.delta":
			if len(ev.Delta)+deltas.Len() > MaxText {
				return Response{}, uncertain
			}
			deltas.WriteString(ev.Delta)
		case "response.completed":
			r := ev.Response
			suffix, matches := strings.CutPrefix(r.Model, model)
			if r.ID == "" || id != "" && id != r.ID || r.Status != "completed" || !matches || suffix != "" && !dateSuffix.MatchString(suffix) {
				return Response{}, uncertain
			}
			var call *Call
			size := 0
			for _, raw := range r.Output {
				size += len(raw)
				var item outputItem
				if json.Unmarshal(raw, &item) != nil {
					return Response{}, uncertain
				}
				if item.Type == "function_call" {
					if !allow || call != nil || item.Status != "completed" || item.Name == "" || !callID.MatchString(item.Call.ID) ||
						argItem != "" && (item.ItemID != argItem || args.Len() > 0 && args.String() != item.Arguments || completeArgs != "" && completeArgs != item.Arguments) {
						return Response{}, uncertain
					}
					call = &item.Call
					continue
				}
				if item.Type == "reasoning" {
					continue
				}
				if item.Type != "message" || item.Role != "assistant" || item.Status != "" && item.Status != "completed" {
					return Response{}, uncertain
				}
				for _, part := range item.Content {
					if part.Type != "output_text" || final.Len()+len(part.Text) > MaxText {
						return Response{}, uncertain
					}
					final.WriteString(part.Text)
				}
			}
			if deltas.Len() > 0 && deltas.String() != final.String() {
				return Response{}, uncertain
			}
			if call != nil {
				if size > MaxText {
					return Response{}, uncertain
				}
				return Response{ID: r.ID, Model: r.Model, Call: call, Items: r.Output}, nil
			}
			if argItem != "" || final.Len() == 0 {
				return Response{}, uncertain
			}
			return Response{ID: r.ID, Model: r.Model, Text: final.String()}, nil
		case "response.function_call_arguments.delta", "response.function_call_arguments.done":
			if !allow || ev.ItemID == "" || argItem != "" && ev.ItemID != argItem || completeArgs != "" {
				return Response{}, uncertain
			}
			argItem = ev.ItemID
			if ev.Type == "response.function_call_arguments.delta" {
				if len(ev.Delta)+args.Len() > 16<<10 {
					return Response{}, uncertain
				}
				args.WriteString(ev.Delta)
			} else {
				if ev.Arguments == "" || len(ev.Arguments) > 16<<10 {
					return Response{}, uncertain
				}
				completeArgs = ev.Arguments
			}
		case "response.output_item.added", "response.output_item.done", "response.content_part.added",
			"response.content_part.done", "response.output_text.done", "response.queued":
		default:
			if !strings.HasPrefix(ev.Type, "response.reasoning") {
				return Response{}, uncertain
			}
		}
	}
	return Response{}, uncertain
}
