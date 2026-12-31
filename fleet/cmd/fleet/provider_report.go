package main

import (
	"bytes"
	"encoding/json"
	"regexp"
	"slices"
	"strings"

	"fleet/internal/jsoncheck"
)

// These are the only public values a read-only adapter may disclose.
// Preserve the protocol order when checking the list of blockers.
type providerCheck struct {
	name   string
	values string
}

type providerContract struct {
	model  string
	target *regexp.Regexp
	checks []providerCheck
}

var providerContracts = map[string]providerContract{
	"openai": {
		model:  "gpt-6-luna",
		target: regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}$`),
		checks: []providerCheck{
			{"config", "ok config_location config_insecure config_changed config_missing config_unreadable config_invalid config_unconfirmed cli_target_required codex_home_required codex_home_shared codex_home_location codex_home_missing codex_home_insecure browser_target_required lab_environment target_missing target_unknown user_unpinned environment_unqualified environment_workspace_mismatch"},
			{"client", "ok not_checked codex_digest_unconfirmed codex_version_unreviewed codex_version_mismatch codex_unavailable codex_home_required client_unconfirmed"},
			{"account", "ok not_checked codex_login_required codex_account_unsupported codex_account_unreadable codex_account_mismatch plan_unconfirmed"},
			{"provider", "ok not_checked provider_unconfirmed"},
			{"catalog", "ok not_checked model_catalog_unconfirmed"},
			{"quota", "ok not_checked budget_account_unconfirmed included_usage_unconfirmed quota_unconfirmed limit_reached spend_control_unconfirmed credits_unconfirmed credits_available quota_expiry_unconfirmed quota_stale allowance_exhausted included_window_missing"},
			{"price", "ok not_checked price_stale price_unconfirmed minimum_price_unconfirmed"},
			{"environment", "cloud_environment_unconfirmed"},
			{"selection", "cloud_model_selection_unconfirmed"},
			{"effort", "cloud_effort_unsupported cloud_effort_unconfirmed"},
			{"speed", "cloud_speed_unconfirmed"},
			{"autoReload", "auto_reload_unconfirmed"},
			{"billing", "cloud_billing_unconfirmed"},
			{"archive", "archive_manual"},
			{"release", "release_unconfirmed"},
		},
	},
	"anthropic": {
		model:  "claude-haiku-5-5",
		target: regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}$`),
		checks: []providerCheck{
			{"config", "ok config_missing config_not_private config_insecure config_invalid config_changed target_unknown cli_target_required cli_config_shared"},
			{"client", "ok not_checked cli_missing cli_insecure cli_unavailable cli_version_mismatch cli_digest_unconfirmed"},
			{"account", "ok not_checked cli_login_required cli_config_mismatch cli_account_mismatch cli_login_expired cli_credentials_exposed cli_status_unexpected"},
			{"provider", "ok not_checked provider_unconfirmed"},
			{"subscription", "ok not_checked subscription_unconfirmed"},
			{"isolation", "tool_isolation_unconfirmed"},
			{"quota", "ok not_checked usage_isolation_unconfirmed quota_unconfirmed quota_scope_unconfirmed quota_exhausted credits_unconfirmed credits_available"},
			{"price", "ok not_checked price_unconfirmed price_stale minimum_price_unconfirmed"},
			{"catalog", "model_catalog_unconfirmed"},
			{"selection", "cloud_model_selection_unconfirmed"},
			{"effort", "cloud_effort_unconfirmed"},
			{"billing", "cloud_billing_unconfirmed"},
			{"archive", "archive_manual"},
			{"release", "release_unconfirmed"},
		},
	},
}

var providerPrice = regexp.MustCompile(`^(0|[1-9][0-9]{0,5})(\.[0-9]{1,8})?$`)

type providerReport struct {
	Version       int               `json:"version"`
	Command       string            `json:"command"`
	Provider      string            `json:"provider"`
	Model         string            `json:"model"`
	Status        string            `json:"status"`
	CanSend       bool              `json:"canSend"`
	BrowserOpened bool              `json:"browserOpened"`
	ModelTurns    int               `json:"modelTurns"`
	Checks        map[string]string `json:"checks"`
	Blockers      []string          `json:"blockers"`
	Price         map[string]string `json:"price,omitempty"`
}

// Reject missing and null fields even when their Go zero value looks safe.
// Never forward an adapter's raw diagnostic or stderr to a caller.
func parseProviderReport(name string, b []byte) (*providerReport, bool) {
	contract, known := providerContracts[name]
	b = bytes.TrimSpace(b)
	if !known || len(b) > 16<<10 || bytes.ContainsAny(b, "\r\n") || !jsoncheck.Unique(b) {
		return nil, false
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(b, &fields) != nil {
		return nil, false
	}
	required := []string{"version", "command", "provider", "model", "status", "canSend", "browserOpened", "modelTurns", "checks", "blockers"}
	for _, k := range required {
		if raw, ok := fields[k]; !ok || bytes.Equal(raw, []byte("null")) {
			return nil, false
		}
	}
	_, priced := fields["price"]
	if len(fields) != len(required) && !(priced && len(fields) == len(required)+1) {
		return nil, false
	}
	var v providerReport
	if json.Unmarshal(b, &v) != nil || v.Version != 1 || v.Command != "eligibility" || v.Provider != name || v.Model != contract.model ||
		v.Status != "blocked" || v.CanSend || v.BrowserOpened || v.ModelTurns != 0 || len(v.Checks) != len(contract.checks) {
		return nil, false
	}
	var denied []string
	for _, check := range contract.checks {
		value := v.Checks[check.name]
		if !slices.Contains(strings.Fields(check.values), value) {
			return nil, false
		}
		if value != "ok" && value != "not_checked" && !slices.Contains(denied, value) {
			denied = append(denied, value)
		}
	}
	if len(denied) == 0 || !slices.Equal(v.Blockers, denied) {
		return nil, false
	}
	// Only the checked client can distinguish an unavailable option
	// from a supported request with no proof of the server's choice.
	if name == "openai" && v.Checks["effort"] == "cloud_effort_unconfirmed" &&
		(v.Checks["client"] != "ok" || v.Checks["config"] != "ok") {
		return nil, false
	}
	if priced != (name == "openai" && v.Checks["price"] == "ok") {
		return nil, false
	}
	if priced {
		if len(v.Price) != 5 || v.Price["model"] != contract.model || v.Price["unit"] != "credits_per_million" {
			return nil, false
		}
		for _, k := range []string{"input", "cachedInput", "output"} {
			if p := v.Price[k]; !providerPrice.MatchString(p) || strings.Trim(p, "0.") == "" {
				return nil, false
			}
		}
	}
	return &v, true
}
