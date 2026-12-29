package profile

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"

	"go.yaml.in/yaml/v3"
)

const (
	maxProfiles = 64
	maxEntries  = 128
)

var (
	nameRe = regexp.MustCompile(`^[a-z][a-z0-9-]{0,62}$`)
	toolRe = regexp.MustCompile(`^[a-z][a-z0-9.+-]{0,62}$`)
	// keyRe limits which unexpected keys are echoed back in errors.
	keyRe = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]{0,31}$`)

	requirements = []string{"required", "optional"}
	revisions    = []string{"approved"}
	transports   = []string{"tailscale"}
	scopes       = []string{"full-access", "auto"}
	systems      = []string{"linux", "darwin"}

	secretWords = []string{
		"secret", "token", "password", "passwd", "passphrase", "credential",
		"apikey", "privatekey", "accesskey", "authkey", "cookie", "bearer",
	}
)

type document struct {
	source         string
	defaultProfile string
	names          []string
	profiles       map[string]*raw
}

// raw is one declared profile. Nil pointers and maps mean "not declared".
type raw struct {
	line        int
	extends     *string
	tools       map[string]string
	agents      map[string]string
	os          *string
	sync        *bool
	revision    *string
	transport   *string
	server      *string
	desktop     *string
	peers       *string
	scope       *string
	cpa         *string
	autoRecover *bool
	replace     *bool
}

type parser struct{ source string }

func (p *parser) fail(n *yaml.Node, path string, kind error, format string, args ...any) error {
	line := 0
	if n != nil {
		line = n.Line
	}
	return &Error{Source: p.source, Line: line, Path: path, Kind: kind, Detail: fmt.Sprintf(format, args...)}
}

func parse(data []byte, source string) (*document, error) {
	p := &parser{source: source}
	dec := yaml.NewDecoder(bytes.NewReader(data))
	var root yaml.Node
	if err := dec.Decode(&root); err != nil {
		if errors.Is(err, io.EOF) {
			return nil, p.fail(nil, "", ErrMissing, "empty document")
		}
		return nil, p.fail(nil, "", ErrSyntax, "%s", sanitizeYAMLError(err))
	}
	var extra yaml.Node
	if err := dec.Decode(&extra); !errors.Is(err, io.EOF) {
		return nil, p.fail(&extra, "", ErrUnsafe, "only one YAML document is allowed")
	}
	if root.Kind != yaml.DocumentNode || len(root.Content) != 1 {
		return nil, p.fail(&root, "", ErrType, "expected a single document")
	}
	return p.document(root.Content[0])
}

// sanitizeYAMLError keeps the library's position but drops quoted input.
func sanitizeYAMLError(err error) string {
	msg := strings.TrimPrefix(err.Error(), "yaml: ")
	if i := strings.IndexAny(msg, "\"'`"); i >= 0 {
		msg = strings.TrimSpace(msg[:i]) + " …"
	}
	return msg
}

type entry struct {
	key   string
	keyN  *yaml.Node
	value *yaml.Node
}

func (p *parser) check(n *yaml.Node, path string) error {
	if n.Kind == yaml.AliasNode {
		return p.fail(n, path, ErrUnsafe, "aliases are not allowed")
	}
	if n.Anchor != "" {
		return p.fail(n, path, ErrUnsafe, "anchors are not allowed")
	}
	if n.Style&yaml.TaggedStyle != 0 {
		return p.fail(n, path, ErrUnsafe, "explicit tags are not allowed")
	}
	return nil
}

// entries validates a mapping and its keys: string keys, no merge keys,
// no secret-like names and no duplicates.
func (p *parser) entries(n *yaml.Node, path string) ([]entry, error) {
	if err := p.check(n, path); err != nil {
		return nil, err
	}
	if n.Kind != yaml.MappingNode {
		return nil, p.fail(n, path, ErrType, "expected a mapping, found %s", kindName(n))
	}
	if len(n.Content)/2 > maxEntries {
		return nil, p.fail(n, path, ErrUnsafe, "more than %d entries", maxEntries)
	}
	seen := map[string]int{}
	out := make([]entry, 0, len(n.Content)/2)
	for i := 0; i+1 < len(n.Content); i += 2 {
		k, v := n.Content[i], n.Content[i+1]
		if err := p.check(k, path); err != nil {
			return nil, err
		}
		if k.Kind != yaml.ScalarNode || k.ShortTag() != "!!str" {
			if k.Kind == yaml.ScalarNode && k.ShortTag() == "!!merge" {
				return nil, p.fail(k, path, ErrUnsafe, "merge keys are not allowed")
			}
			return nil, p.fail(k, path, ErrType, "keys must be strings")
		}
		key := k.Value
		if isSecret(key) {
			return nil, p.fail(k, join(path, displaySecret(key)), ErrSecret, "credentials must not appear in a profile")
		}
		if first, dup := seen[key]; dup {
			return nil, p.fail(k, join(path, display(key)), ErrDuplicate, "first defined at line %d", first)
		}
		seen[key] = k.Line
		out = append(out, entry{key: key, keyN: k, value: v})
	}
	return out, nil
}

// fields walks a fixed-schema mapping and rejects unknown keys.
func (p *parser) fields(n *yaml.Node, path string, handlers map[string]func(*yaml.Node, string) error) error {
	es, err := p.entries(n, path)
	if err != nil {
		return err
	}
	for _, e := range es {
		h, ok := handlers[e.key]
		if !ok {
			return p.fail(e.keyN, path, ErrUnknownField, "%s", display(e.key))
		}
		if err := h(e.value, join(path, e.key)); err != nil {
			return err
		}
	}
	return nil
}

func (p *parser) scalar(n *yaml.Node, path, tag string) (string, error) {
	if err := p.check(n, path); err != nil {
		return "", err
	}
	if n.Kind != yaml.ScalarNode || n.ShortTag() != tag {
		return "", p.fail(n, path, ErrType, "expected %s, found %s", tagName(tag), kindName(n))
	}
	return n.Value, nil
}

func (p *parser) enum(dst **string, allowed []string) func(*yaml.Node, string) error {
	return func(n *yaml.Node, path string) error {
		v, err := p.scalar(n, path, "!!str")
		if err != nil {
			return err
		}
		for _, a := range allowed {
			if v == a {
				*dst = &v
				return nil
			}
		}
		return p.fail(n, path, ErrValue, "expected one of %s", strings.Join(allowed, ", "))
	}
}

func (p *parser) ref(dst **string) func(*yaml.Node, string) error {
	return func(n *yaml.Node, path string) error {
		v, err := p.scalar(n, path, "!!str")
		if err != nil {
			return err
		}
		if isSecret(v) {
			return p.fail(n, path, ErrSecret, "references must name a policy, not hold credentials")
		}
		if !nameRe.MatchString(v) {
			return p.fail(n, path, ErrValue, "expected a reference name matching %s", nameRe)
		}
		*dst = &v
		return nil
	}
}

func (p *parser) boolean(dst **bool) func(*yaml.Node, string) error {
	return func(n *yaml.Node, path string) error {
		v, err := p.scalar(n, path, "!!bool")
		if err != nil {
			return err
		}
		b := strings.EqualFold(v, "true")
		*dst = &b
		return nil
	}
}

func (p *parser) requirementMap(dst *map[string]string, keyRe *regexp.Regexp) func(*yaml.Node, string) error {
	return func(n *yaml.Node, path string) error {
		es, err := p.entries(n, path)
		if err != nil {
			return err
		}
		m := make(map[string]string, len(es))
		for _, e := range es {
			if !keyRe.MatchString(e.key) {
				return p.fail(e.keyN, path, ErrValue, "name %s must match %s", display(e.key), keyRe)
			}
			var v *string
			if err := p.enum(&v, requirements)(e.value, join(path, e.key)); err != nil {
				return err
			}
			m[e.key] = *v
		}
		*dst = m
		return nil
	}
}

func (p *parser) document(n *yaml.Node) (*document, error) {
	doc := &document{source: p.source, profiles: map[string]*raw{}}
	var version, def *string
	var profilesNode *yaml.Node
	err := p.fields(n, "", map[string]func(*yaml.Node, string) error{
		"version": func(v *yaml.Node, path string) error {
			s, err := p.scalar(v, path, "!!int")
			if err != nil {
				return err
			}
			if s != "1" {
				return p.fail(v, path, ErrVersion, "only version 1 is supported")
			}
			version = &s
			return nil
		},
		"defaultProfile": func(v *yaml.Node, path string) error {
			s, err := p.scalar(v, path, "!!str")
			if err != nil {
				return err
			}
			if !nameRe.MatchString(s) {
				return p.fail(v, path, ErrValue, "expected a profile name matching %s", nameRe)
			}
			def = &s
			return nil
		},
		"profiles": func(v *yaml.Node, path string) error {
			profilesNode = v
			return p.profiles(doc, v, path)
		},
	})
	if err != nil {
		return nil, err
	}
	switch {
	case version == nil:
		return nil, p.fail(n, "version", ErrMissing, "required")
	case profilesNode == nil:
		return nil, p.fail(n, "profiles", ErrMissing, "required")
	case def == nil:
		return nil, p.fail(n, "defaultProfile", ErrMissing, "required")
	}
	if _, ok := doc.profiles[*def]; !ok {
		return nil, p.fail(n, "defaultProfile", ErrNotFound, "%q is not defined", *def)
	}
	doc.defaultProfile = *def
	return doc, nil
}

func (p *parser) profiles(doc *document, n *yaml.Node, path string) error {
	es, err := p.entries(n, path)
	if err != nil {
		return err
	}
	if len(es) == 0 {
		return p.fail(n, path, ErrMissing, "at least one profile is required")
	}
	if len(es) > maxProfiles {
		return p.fail(n, path, ErrUnsafe, "more than %d profiles", maxProfiles)
	}
	for _, e := range es {
		if !nameRe.MatchString(e.key) {
			return p.fail(e.keyN, path, ErrValue, "profile name %s must match %s", display(e.key), nameRe)
		}
		r, err := p.profile(e.value, join(path, e.key))
		if err != nil {
			return err
		}
		doc.names = append(doc.names, e.key)
		doc.profiles[e.key] = r
	}
	return nil
}

func (p *parser) profile(n *yaml.Node, path string) (*raw, error) {
	r := &raw{line: n.Line}
	err := p.fields(n, path, map[string]func(*yaml.Node, string) error{
		"extends": func(v *yaml.Node, path string) error {
			s, err := p.scalar(v, path, "!!str")
			if err != nil {
				return err
			}
			if !nameRe.MatchString(s) {
				return p.fail(v, path, ErrValue, "expected a profile name matching %s", nameRe)
			}
			r.extends = &s
			return nil
		},
		"tools":  p.requirementMap(&r.tools, toolRe),
		"agents": p.requirementMap(&r.agents, nameRe),
		"platform": func(v *yaml.Node, path string) error {
			return p.fields(v, path, map[string]func(*yaml.Node, string) error{
				"os": p.enum(&r.os, systems),
			})
		},
		"agentHome": func(v *yaml.Node, path string) error {
			return p.fields(v, path, map[string]func(*yaml.Node, string) error{
				"sync":     p.boolean(&r.sync),
				"revision": p.enum(&r.revision, revisions),
			})
		},
		"network": func(v *yaml.Node, path string) error {
			return p.fields(v, path, map[string]func(*yaml.Node, string) error{
				"transport": p.enum(&r.transport, transports),
			})
		},
		"t3": func(v *yaml.Node, path string) error {
			return p.fields(v, path, map[string]func(*yaml.Node, string) error{
				"server":  p.enum(&r.server, requirements),
				"desktop": p.enum(&r.desktop, requirements),
				"mesh": func(v *yaml.Node, path string) error {
					return p.fields(v, path, map[string]func(*yaml.Node, string) error{
						"peers": p.ref(&r.peers),
						"scope": p.enum(&r.scope, scopes),
					})
				},
			})
		},
		"lifecycle": func(v *yaml.Node, path string) error {
			return p.fields(v, path, map[string]func(*yaml.Node, string) error{
				"autoRecover": p.boolean(&r.autoRecover),
				"replace":     p.boolean(&r.replace),
			})
		},
		"integrations": func(v *yaml.Node, path string) error {
			return p.fields(v, path, map[string]func(*yaml.Node, string) error{
				"cpa": p.ref(&r.cpa),
			})
		},
	})
	return r, err
}

func isSecret(s string) bool {
	norm := strings.NewReplacer("-", "", "_", "", ".", "", " ", "").Replace(strings.ToLower(s))
	for _, w := range secretWords {
		if strings.Contains(norm, w) {
			return true
		}
	}
	return false
}

func validName(s string) bool { return nameRe.MatchString(s) }

// display echoes a key only when it is short and identifier-like.
func display(s string) string {
	if keyRe.MatchString(s) {
		return fmt.Sprintf("%q", s)
	}
	return "<redacted>"
}

// displaySecret echoes a secret-like key only when it is short enough to be
// a field name rather than credential material.
func displaySecret(s string) string {
	if len(s) <= 16 {
		return display(s)
	}
	return "<redacted>"
}

func join(path, key string) string {
	if path == "" {
		return key
	}
	return path + "." + key
}

func kindName(n *yaml.Node) string {
	switch n.Kind {
	case yaml.MappingNode:
		return "mapping"
	case yaml.SequenceNode:
		return "sequence"
	case yaml.ScalarNode:
		return tagName(n.ShortTag())
	case yaml.AliasNode:
		return "alias"
	}
	return "document"
}

func tagName(tag string) string {
	switch tag {
	case "!!str":
		return "string"
	case "!!int":
		return "integer"
	case "!!bool":
		return "boolean"
	case "!!null":
		return "null"
	case "!!float":
		return "float"
	}
	return strings.TrimPrefix(tag, "!!")
}
