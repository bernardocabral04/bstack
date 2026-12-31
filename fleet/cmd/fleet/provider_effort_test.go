package main

import (
	"encoding/json"
	"slices"
	"testing"
)

func TestProviderContractEffortRequest(t *testing.T) {
	for _, tc := range []struct {
		check, value string
		valid        bool
	}{
		{"", "", true}, {"client", "not_checked", false}, {"client", "codex_digest_unconfirmed", false},
		{"config", "config_changed", false}, {"catalog", "model_catalog_unconfirmed", true},
		{"account", "codex_login_required", true},
	} {
		t.Run(tc.value, func(t *testing.T) {
			v := providerSample(t, "openai")
			v.Checks["effort"] = "cloud_effort_unconfirmed"
			if tc.check != "" {
				v.Checks[tc.check] = tc.value
			}
			if tc.check == "account" {
				for _, key := range []string{"provider", "catalog", "quota"} {
					v.Checks[key] = "not_checked"
				}
			}
			if tc.check == "catalog" || tc.check == "account" {
				v.Checks["price"] = "not_checked"
				v.Price = nil
			}
			v.Blockers = nil
			for _, k := range providerContracts["openai"].checks {
				item := v.Checks[k.name]
				if item != "not_checked" && item != "ok" && !slices.Contains(v.Blockers, item) {
					v.Blockers = append(v.Blockers, item)
				}
			}
			b, err := json.Marshal(v)
			got, ok := parseProviderReport("openai", b)
			if err != nil || ok != tc.valid || ok && (got.CanSend || got.ModelTurns != 0 || len(got.Blockers) < 7) {
				t.Fatal(err, tc, ok, got)
			}
			if tc.valid {
				v.Checks["effort"] = "ok"
				v.Blockers = slices.DeleteFunc(v.Blockers, func(s string) bool { return s == "cloud_effort_unconfirmed" })
				b, _ = json.Marshal(v)
				if _, ok := parseProviderReport("openai", b); ok {
					t.Fatal("client option interpreted as server proof")
				}
			}
		})
	}
}
