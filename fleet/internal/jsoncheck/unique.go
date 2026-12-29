// Package jsoncheck rejects ambiguous keys before decoding into Go structs.
package jsoncheck

import (
	"bytes"
	"encoding/json"
	"strings"
	"unicode/utf8"
)

// Unique checks one value. The caller must also decode the complete document.
func Unique(data []byte) bool {
	return utf8.Valid(data) && unique(json.NewDecoder(bytes.NewReader(data)), 0)
}

// encoding/json normally accepts a second spelling of a field and replaces
// the previous value. Neither a policy nor a receipt can be ambiguous.
func unique(dec *json.Decoder, depth int) bool {
	if depth > 40 {
		return false
	}
	tok, err := dec.Token()
	if err != nil {
		return false
	}
	if tok != json.Delim('{') && tok != json.Delim('[') {
		return true
	}
	seen := map[string]bool{}
	for dec.More() {
		if tok == json.Delim('{') {
			k, err := dec.Token()
			key, ok := k.(string)
			key = strings.ToLower(key)
			if err != nil || !ok || seen[key] {
				return false
			}
			seen[key] = true
		}
		if !unique(dec, depth+1) {
			return false
		}
	}
	_, err = dec.Token()
	return err == nil
}
