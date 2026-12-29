package inference

import (
	"encoding/json"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"

	"fleet/internal/jsoncheck"
)

// Tools are private operator policy. Only the function schema goes to CPA.
type Tool struct {
	Name        string            `json:"name"`
	Description string            `json:"description"`
	Parameters  map[string]string `json:"parameters"`
	Threads     []string          `json:"threads"`
	Path        string            `json:"path"`
	SHA         string            `json:"sha256"`
}

const MaxCalls = 4

var identifier = regexp.MustCompile("^[a-z][a-z0-9_]{0,62}$")
var threadID = regexp.MustCompile("^[a-zA-Z0-9][a-zA-Z0-9.:%_-]{0,511}$")
var digest = regexp.MustCompile("^[a-f0-9]{64}$")
var callID = regexp.MustCompile("^[a-zA-Z0-9_:-]{1,256}$")

func (c Config) ForThread(thread string) []Tool {
	var out []Tool
	for _, t := range c.Tools {
		if slices.Contains(t.Threads, thread) {
			// Grants for other threads must not invalidate an in-flight turn.
			t.Threads = []string{thread}
			out = append(out, t)
		}
	}
	return out
}

func (c Config) validTools() bool {
	if len(c.Tools) > 16 {
		return false
	}
	seen := map[string]bool{}
	for _, t := range c.Tools {
		if !identifier.MatchString(t.Name) || seen[t.Name] || len(t.Description) == 0 || len(t.Description) > 1024 || !filepath.IsAbs(t.Path) || !digest.MatchString(t.SHA) || len(t.Threads) == 0 || len(t.Parameters) > 16 || t.Parameters == nil {
			return false
		}
		seen[t.Name] = true
		for _, id := range t.Threads {
			if !threadID.MatchString(id) {
				return false
			}
		}
		for k, v := range t.Parameters {
			if !identifier.MatchString(k) || len(v) == 0 || len(v) > 512 {
				return false
			}
		}
	}
	return true
}

func (t Tool) schema() any {
	props := map[string]any{}
	keys := []string{}
	for name, desc := range t.Parameters {
		props[name] = map[string]string{"type": "string", "description": desc}
		keys = append(keys, name)
	}
	sort.Strings(keys)
	return map[string]any{"type": "function", "name": t.Name, "description": t.Description, "strict": true,
		"parameters": map[string]any{"type": "object", "properties": props, "required": keys, "additionalProperties": false}}
}

type Call struct {
	ID        string `json:"call_id"`
	Name      string `json:"name"`
	Arguments string `json:"arguments"`
}

// Authorize the final call, never streamed fragments or a tool chosen by the guest.
func (c Call) Resolve(tools []Tool) (Tool, map[string]string, bool) {
	var args map[string]string
	b := []byte(c.Arguments)
	if !callID.MatchString(c.ID) || len(b) > 16<<10 || !jsoncheck.Unique(b) || json.Unmarshal(b, &args) != nil || args == nil {
		return Tool{}, nil, false
	}
	for _, t := range tools {
		if t.Name != c.Name || len(args) != len(t.Parameters) {
			continue
		}
		for k, v := range args {
			if _, ok := t.Parameters[k]; !ok || v == "" || len(v) > 4096 || strings.ContainsRune(v, 0) {
				return Tool{}, nil, false
			}
		}
		return t, args, true
	}
	return Tool{}, nil, false
}
