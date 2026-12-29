package transport

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"path/filepath"
	"reflect"
	"strings"
	"time"
	"unicode/utf8"
)

// MaxGrant bounds a grant's lifetime. A grant authorises one request only.
const MaxGrant = time.Hour

// MaxPayload bounds the request body carried by the transport.
const MaxPayload = 64 << 10

var (
	ErrPolicy    = errors.New("policy invalid")
	ErrEndpoints = errors.New("endpoints invalid")
)

// Identity names a destination exactly. The name alone is never enough.
type Identity struct {
	Name       string `json:"name"`
	Generation int    `json:"generation"`
}

func (i Identity) valid() bool { return ValidName(i.Name) && i.Generation > 0 }

// Grant authorises exactly one request ID towards exactly one destination,
// inside a bounded window. PayloadSHA256, when set, also pins the body.
type Grant struct {
	ID            string    `json:"id"`
	RequestID     string    `json:"requestId"`
	Destination   Identity  `json:"destination"`
	IssuedAt      time.Time `json:"issuedAt"`
	ExpiresAt     time.Time `json:"expiresAt"`
	PayloadSHA256 string    `json:"payloadSha256,omitempty"`
}

type policyFile struct {
	Version     int          `json:"version"`
	Grants      []Grant      `json:"grants"`
	Successions []Succession `json:"successions,omitempty"`
}

// Adapter is a fixed operator-chosen executable. Fleet appends nothing to
// argv; the request goes through stdin.
type Adapter struct {
	Argv           []string `json:"argv"`
	TimeoutSeconds int      `json:"timeoutSeconds,omitempty"`
}

// Endpoint is one destination with its primary queue and its single
// pre-authorised reserve.
type Endpoint struct {
	Identity
	Primary Adapter `json:"primary"`
	Reserve Adapter `json:"reserve"`
}

type endpointsFile struct {
	Version      int        `json:"version"`
	Destinations []Endpoint `json:"destinations"`
}

// strict decodes exactly one JSON value into v. It refuses anything a reader
// could interpret differently: invalid UTF-8, duplicate keys at any depth,
// keys that only match a field case-insensitively, unknown fields and any
// trailing data, including a stray closing bracket.
func strict(raw []byte, v any) error {
	if err := unambiguous(raw, reflect.TypeOf(v)); err != nil {
		return err
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return ErrInput
	}
	return nil
}

// unambiguous checks raw holds a single value with unique keys. With t, each
// object bound to a struct may only use that struct's exact JSON names.
func unambiguous(raw []byte, t reflect.Type) error {
	if !utf8.Valid(raw) {
		return ErrInput
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	if err := walk(d, t, 0); err != nil {
		return ErrInput
	}
	if _, err := d.Token(); err != io.EOF {
		return ErrInput
	}
	return nil
}

var (
	rawType  = reflect.TypeOf(json.RawMessage(nil))
	timeType = reflect.TypeOf(time.Time{})
)

func walk(d *json.Decoder, t reflect.Type, depth int) error {
	if depth > 64 {
		return ErrInput
	}
	for t != nil && t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	if t == rawType {
		t = nil
	}
	tok, err := d.Token()
	if err != nil {
		return err
	}
	delim, ok := tok.(json.Delim)
	if !ok {
		return nil
	}
	switch delim {
	case '[':
		var elem reflect.Type
		if t != nil && (t.Kind() == reflect.Slice || t.Kind() == reflect.Array) {
			elem = t.Elem()
		}
		for d.More() {
			if err := walk(d, elem, depth+1); err != nil {
				return err
			}
		}
	case '{':
		var fields map[string]reflect.Type
		var elem reflect.Type
		if t != nil && t.Kind() == reflect.Struct && t != timeType {
			fields = jsonFields(t)
		} else if t != nil && t.Kind() == reflect.Map {
			elem = t.Elem()
		}
		seen := map[string]bool{}
		for d.More() {
			kt, err := d.Token()
			if err != nil {
				return err
			}
			k, _ := kt.(string)
			if seen[k] {
				return ErrInput
			}
			seen[k] = true
			ft := elem
			if fields != nil {
				if ft, ok = fields[k]; !ok {
					return ErrInput
				}
			}
			if err := walk(d, ft, depth+1); err != nil {
				return err
			}
		}
	default:
		return ErrInput
	}
	_, err = d.Token()
	return err
}

// jsonFields lists the exact JSON names of a struct, embedded fields included.
func jsonFields(t reflect.Type) map[string]reflect.Type {
	out := map[string]reflect.Type{}
	for i := 0; i < t.NumField(); i++ {
		f := t.Field(i)
		name, _, _ := strings.Cut(f.Tag.Get("json"), ",")
		if name == "-" {
			continue
		}
		if f.Anonymous && name == "" && f.Type.Kind() == reflect.Struct {
			for k, v := range jsonFields(f.Type) {
				if _, ok := out[k]; !ok {
					out[k] = v
				}
			}
			continue
		}
		if !f.IsExported() {
			continue
		}
		if name == "" {
			name = f.Name
		}
		out[name] = f.Type
	}
	return out
}

func (a Adapter) valid() bool {
	if len(a.Argv) == 0 || len(a.Argv) > 32 || !filepath.IsAbs(a.Argv[0]) {
		return false
	}
	for _, s := range a.Argv {
		if s == "" || len(s) > 4096 || bytes.ContainsAny([]byte(s), "\x00\n") {
			return false
		}
	}
	return a.TimeoutSeconds >= 0 && a.TimeoutSeconds <= 60
}

// loadPolicy reads policy.json. One invalid grant invalidates the whole file.
func (h Home) loadPolicy() ([]Grant, error) {
	p, err := h.policyFile()
	if err != nil {
		return nil, err
	}
	return p.Grants, nil
}

// policyFile reads and validates policy.json as a whole, successions included.
func (h Home) policyFile() (policyFile, error) {
	raw, err := readPrivate(filepath.Join(h.Dir, "policy.json"))
	if err != nil {
		return policyFile{}, err
	}
	var p policyFile
	if strict(raw, &p) != nil || p.Version != 1 || !validSuccessions(p.Successions) {
		return policyFile{}, ErrPolicy
	}
	ids, reqs := map[string]bool{}, map[string]bool{}
	for _, g := range p.Grants {
		if !ValidID(g.ID) || !ValidID(g.RequestID) || !g.Destination.valid() || ids[g.ID] || reqs[g.RequestID] ||
			g.IssuedAt.IsZero() || !g.ExpiresAt.After(g.IssuedAt) || g.ExpiresAt.Sub(g.IssuedAt) > MaxGrant ||
			(g.PayloadSHA256 != "" && !digestRe.MatchString(g.PayloadSHA256)) {
			return policyFile{}, ErrPolicy
		}
		ids[g.ID], reqs[g.RequestID] = true, true
	}
	return p, nil
}

func (h Home) loadEndpoints() ([]Endpoint, error) {
	raw, err := readPrivate(filepath.Join(h.Dir, "endpoints.json"))
	if err != nil {
		return nil, err
	}
	var e endpointsFile
	if strict(raw, &e) != nil || e.Version != 1 {
		return nil, ErrEndpoints
	}
	seen := map[string]bool{}
	for _, d := range e.Destinations {
		if !d.valid() || seen[d.Name] || !d.Primary.valid() || !d.Reserve.valid() {
			return nil, ErrEndpoints
		}
		seen[d.Name] = true
	}
	return e.Destinations, nil
}

func (h Home) endpoint(id Identity) (Endpoint, string) {
	eps, err := h.loadEndpoints()
	if err != nil {
		return Endpoint{}, reasonFor(err, "endpoints")
	}
	for _, e := range eps {
		if e.Name == id.Name {
			if e.Generation != id.Generation {
				return Endpoint{}, "generation_mismatch"
			}
			return e, ""
		}
	}
	return Endpoint{}, "unknown_destination"
}

func reasonFor(err error, file string) string {
	switch {
	case errors.Is(err, ErrMissing):
		return file + "_missing"
	case errors.Is(err, ErrUnsafe):
		return file + "_insecure"
	}
	return file + "_invalid"
}

// Canonical compacts a JSON object payload and returns it with its digest.
func Canonical(raw []byte) ([]byte, string, error) {
	if len(raw) > MaxPayload {
		return nil, "", ErrInput
	}
	if unambiguous(raw, nil) != nil {
		return nil, "", ErrInput
	}
	var obj map[string]json.RawMessage
	if json.Unmarshal(raw, &obj) != nil || obj == nil {
		return nil, "", ErrInput
	}
	// Use the same escaping as the JSON envelope on stdin and on disk.
	// Otherwise a command containing e.g. "&&" changes digest in transit.
	b, err := json.Marshal(json.RawMessage(raw))
	if err != nil || len(b) > MaxPayload {
		return nil, "", ErrInput
	}
	sum := sha256.Sum256(b)
	return b, hex.EncodeToString(sum[:]), nil
}

// authorise finds the grant that permits this exact request, or a reason.
func authorise(grants []Grant, grant, request string, dst Identity, digest string, now time.Time) string {
	for _, g := range grants {
		if g.ID != grant {
			continue
		}
		switch {
		case g.RequestID != request:
			return "grant_request_mismatch"
		case g.Destination != dst:
			return "grant_destination_mismatch"
		case now.Before(g.IssuedAt):
			return "grant_not_yet_valid"
		case !now.Before(g.ExpiresAt):
			return "grant_expired"
		case g.PayloadSHA256 != "" && g.PayloadSHA256 != digest:
			return "grant_payload_mismatch"
		}
		return ""
	}
	return "no_grant"
}
