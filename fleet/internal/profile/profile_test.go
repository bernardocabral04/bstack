package profile

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"

	"fleet/examples"
)

const head = "version: 1\ndefaultProfile: base\nprofiles:\n"

func loadString(t *testing.T, yaml, name string) (Profile, error) {
	t.Helper()
	return load([]byte(yaml), "test.yaml", name)
}

func TestEmbeddedExampleResolvesEveryProfile(t *testing.T) {
	names := []string{"base", "default", "development", "frontend", "backend", "mobile", "research"}
	digests := map[string]string{}
	for _, name := range names {
		p, err := Load("", name)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if p.Name != name {
			t.Fatalf("name = %q, want %q", p.Name, name)
		}
		if !strings.HasPrefix(p.Digest, "sha256:") || len(p.Digest) != len("sha256:")+64 {
			t.Fatalf("%s: digest %q", name, p.Digest)
		}
		if other, dup := digests[p.Digest]; dup {
			t.Fatalf("%s and %s share a digest", name, other)
		}
		digests[p.Digest] = name
		// Everything from base is inherited by every profile.
		if p.Tools["git"] != "required" || p.Tools["gh"] != "optional" || !p.AgentHomeSync ||
			p.Revision != "approved" || p.Transport != "tailscale" || p.Server != "required" ||
			p.Desktop != "optional" || p.Peers != "approved-executors" || p.Scope != "full-access" ||
			!p.AutoRecover || p.Replace {
			t.Fatalf("%s lost base settings: %+v", name, p)
		}
	}
}

func TestEmbeddedDefaultProfile(t *testing.T) {
	p, err := Load("", "")
	if err != nil {
		t.Fatal(err)
	}
	want := Profile{
		Name:          "default",
		Tools:         map[string]string{"git": "required", "gh": "optional", "node": "required", "bun": "required"},
		Agents:        map[string]string{"claude": "required", "codex": "optional"},
		AgentHomeSync: true,
		Revision:      "approved",
		Transport:     "tailscale",
		Server:        "required",
		Desktop:       "optional",
		Peers:         "approved-executors",
		Scope:         "full-access",
		CPA:           "work",
		AutoRecover:   true,
	}
	want.Digest = p.Digest
	if !reflect.DeepEqual(p, want) {
		t.Fatalf("got %+v\nwant %+v", p, want)
	}
}

func TestEmbeddedInheritanceDetails(t *testing.T) {
	for _, c := range []struct {
		name          string
		tools, agents map[string]string
		os, cpa       string
	}{
		{"development", map[string]string{"git": "required", "gh": "optional", "node": "required", "bun": "required", "docker": "optional"},
			map[string]string{"claude": "required", "codex": "required"}, "", "work"},
		{"frontend", map[string]string{"git": "required", "gh": "optional", "node": "required", "bun": "required", "docker": "optional", "chromium": "required"},
			map[string]string{"claude": "required", "codex": "required"}, "", "work"},
		{"backend", map[string]string{"git": "required", "gh": "optional", "node": "required", "bun": "required", "docker": "required"},
			map[string]string{"claude": "required", "codex": "required"}, "", "work"},
		{"mobile", map[string]string{"git": "required", "gh": "optional", "node": "required", "bun": "required", "docker": "optional", "xcode": "required"},
			map[string]string{"claude": "required", "codex": "required"}, "darwin", "work"},
		{"research", map[string]string{"git": "required", "gh": "optional", "python": "required"},
			map[string]string{"claude": "required"}, "", ""},
		{"base", map[string]string{"git": "required", "gh": "optional"}, map[string]string{}, "", ""},
	} {
		p, err := Load("", c.name)
		if err != nil {
			t.Fatalf("%s: %v", c.name, err)
		}
		if !reflect.DeepEqual(p.Tools, c.tools) || !reflect.DeepEqual(p.Agents, c.agents) || p.OS != c.os || p.CPA != c.cpa {
			t.Fatalf("%s: got tools=%v agents=%v os=%q cpa=%q", c.name, p.Tools, p.Agents, p.OS, p.CPA)
		}
	}
}

func TestLoadFileMatchesEmbedded(t *testing.T) {
	path := filepath.Join(t.TempDir(), "fleet.yaml")
	if err := os.WriteFile(path, examples.FleetYAML(), 0o600); err != nil {
		t.Fatal(err)
	}
	a, err := Load(path, "frontend")
	if err != nil {
		t.Fatal(err)
	}
	b, err := Load("", "frontend")
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(a, b) {
		t.Fatalf("file and embedded differ:\n%+v\n%+v", a, b)
	}
}

func TestEmbeddedCopyIsIsolated(t *testing.T) {
	b := examples.FleetYAML()
	for i := range b {
		b[i] = 0
	}
	if _, err := Load("", ""); err != nil {
		t.Fatalf("mutating the returned copy affected the embedded file: %v", err)
	}
}

func TestDigestIsDeterministicAndContentSensitive(t *testing.T) {
	a := head + "  base:\n    tools:\n      git: required\n      node: optional\n"
	b := "# reordered\nprofiles:\n  base:\n    tools: {node: optional, git: required}\ndefaultProfile: base\nversion: 1\n"
	c := head + "  base:\n    tools:\n      git: required\n      node: required\n"
	pa, err := loadString(t, a, "")
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 20; i++ {
		again, _ := loadString(t, a, "")
		if again.Digest != pa.Digest {
			t.Fatal("digest changed between loads")
		}
	}
	pb, err := loadString(t, b, "")
	if err != nil {
		t.Fatal(err)
	}
	if pa.Digest != pb.Digest {
		t.Fatal("key order or formatting changed the digest")
	}
	pc, err := loadString(t, c, "")
	if err != nil {
		t.Fatal(err)
	}
	if pa.Digest == pc.Digest {
		t.Fatal("different content produced the same digest")
	}
	if digest(pa) != pa.Digest {
		t.Fatal("digest is not reproducible from the profile")
	}
}

func TestJSONTags(t *testing.T) {
	p, err := Load("", "mobile")
	if err != nil {
		t.Fatal(err)
	}
	b, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	var m map[string]any
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatal(err)
	}
	want := []string{"name", "digest", "os", "tools", "agents", "agentHomeSync", "revision", "transport",
		"server", "desktop", "peers", "scope", "cpa", "autoRecover", "replace"}
	if len(m) != len(want) {
		t.Fatalf("json keys: %v", m)
	}
	for _, k := range want {
		if _, ok := m[k]; !ok {
			t.Fatalf("missing json key %q in %s", k, b)
		}
	}
	empty, err := loadString(t, head+"  base: {}\n", "")
	if err != nil {
		t.Fatal(err)
	}
	b, _ = json.Marshal(empty)
	if !strings.Contains(string(b), `"tools":{}`) || !strings.Contains(string(b), `"agents":{}`) {
		t.Fatalf("empty maps must encode as {}: %s", b)
	}
}

func TestInheritanceOverrides(t *testing.T) {
	y := head + `  base:
    tools: {git: required, docker: required}
    agentHome: {sync: true, revision: approved}
    lifecycle: {autoRecover: true, replace: true}
    t3: {server: required, mesh: {peers: lab, scope: full-access}}
  child:
    extends: base
    tools: {docker: optional, node: required}
    agentHome: {sync: false}
    lifecycle: {replace: false}
    t3: {mesh: {scope: auto}}
  grandchild:
    extends: child
    platform: {os: linux}
`
	p, err := loadString(t, y, "grandchild")
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(p.Tools, map[string]string{"git": "required", "docker": "optional", "node": "required"}) {
		t.Fatalf("tools %v", p.Tools)
	}
	if p.AgentHomeSync || p.Revision != "approved" || !p.AutoRecover || p.Replace ||
		p.Peers != "lab" || p.Scope != "auto" || p.Server != "required" || p.OS != "linux" {
		t.Fatalf("overrides not applied: %+v", p)
	}
	base, err := loadString(t, y, "base")
	if err != nil {
		t.Fatal(err)
	}
	if base.Tools["docker"] != "required" || !base.Replace || base.Scope != "full-access" || base.Tools["node"] != "" {
		t.Fatalf("child leaked into parent: %+v", base)
	}
}

func TestParentDeclaredAfterChild(t *testing.T) {
	y := "version: 1\ndefaultProfile: c\nprofiles:\n  c: {extends: b}\n  b: {extends: a}\n  a: {tools: {git: required}}\n"
	p, err := loadString(t, y, "")
	if err != nil {
		t.Fatal(err)
	}
	if p.Tools["git"] != "required" {
		t.Fatalf("%+v", p)
	}
}

func TestRejections(t *testing.T) {
	for _, c := range []struct {
		name, yaml string
		kind       error
	}{
		// Document shape.
		{"empty file", "", ErrMissing},
		{"comment only", "# nothing\n", ErrMissing},
		{"syntax", "version: 1\nprofiles: [\n", ErrSyntax},
		{"tab indentation", "version: 1\nprofiles:\n\tbase: {}\n", ErrSyntax},
		{"two documents", head + "  base: {}\n---\nversion: 1\n", ErrUnsafe},
		{"root sequence", "- a\n", ErrType},
		{"root scalar", "hello\n", ErrType},
		{"missing version", "defaultProfile: base\nprofiles:\n  base: {}\n", ErrMissing},
		{"missing profiles", "version: 1\ndefaultProfile: base\n", ErrMissing},
		{"missing default", "version: 1\nprofiles:\n  base: {}\n", ErrMissing},
		{"no profiles", "version: 1\ndefaultProfile: base\nprofiles: {}\n", ErrMissing},
		{"null profiles", "version: 1\ndefaultProfile: base\nprofiles:\n", ErrType},
		{"default undefined", "version: 1\ndefaultProfile: other\nprofiles:\n  base: {}\n", ErrNotFound},

		// Version.
		{"version 2", "version: 2\ndefaultProfile: base\nprofiles:\n  base: {}\n", ErrVersion},
		{"version string", "version: \"1\"\ndefaultProfile: base\nprofiles:\n  base: {}\n", ErrType},
		{"version float", "version: 1.0\ndefaultProfile: base\nprofiles:\n  base: {}\n", ErrType},
		{"version hex", "version: 0x1\ndefaultProfile: base\nprofiles:\n  base: {}\n", ErrVersion},

		// Unknown fields at every level.
		{"unknown top", head + "  base: {}\nextra: 1\n", ErrUnknownField},
		{"unknown profile field", head + "  base: {commands: [rm]}\n", ErrUnknownField},
		{"unknown agentHome", head + "  base: {agentHome: {branch: main}}\n", ErrUnknownField},
		{"unknown network", head + "  base: {network: {address: 10.0.0.1}}\n", ErrUnknownField},
		{"unknown t3", head + "  base: {t3: {port: 3773}}\n", ErrUnknownField},
		{"unknown mesh", head + "  base: {t3: {server: required, mesh: {peers: a, scope: auto, ttl: 1}}}\n", ErrUnknownField},
		{"unknown lifecycle", head + "  base: {lifecycle: {destroy: true}}\n", ErrUnknownField},
		{"unknown integrations", head + "  base: {integrations: {github: work}}\n", ErrUnknownField},
		{"unknown platform", head + "  base: {platform: {arch: arm64}}\n", ErrUnknownField},
		{"case sensitive keys", head + "  base: {Tools: {git: required}}\n", ErrUnknownField},

		// Duplicates.
		{"duplicate top", head + "  base: {}\nversion: 1\n", ErrDuplicate},
		{"duplicate profile", head + "  base: {}\n  base: {}\n", ErrDuplicate},
		{"duplicate tool", head + "  base:\n    tools:\n      git: required\n      git: optional\n", ErrDuplicate},
		{"duplicate flow tool", head + "  base: {tools: {git: required, git: required}}\n", ErrDuplicate},
		{"duplicate section", head + "  base:\n    tools: {}\n    tools: {}\n", ErrDuplicate},
		{"duplicate quoted", head + "  base: {tools: {git: required, \"git\": optional}}\n", ErrDuplicate},

		// Wrong types.
		{"profile null", head + "  base:\n", ErrType},
		{"profile sequence", head + "  base: [a]\n", ErrType},
		{"tools sequence", head + "  base: {tools: [git]}\n", ErrType},
		{"tools null", head + "  base: {tools: }\n", ErrType},
		{"tool bool", head + "  base: {tools: {git: true}}\n", ErrType},
		{"tool null", head + "  base: {tools: {git: }}\n", ErrType},
		{"tool nested", head + "  base: {tools: {git: {version: 2}}}\n", ErrType},
		{"sync string", head + "  base: {agentHome: {sync: \"true\"}}\n", ErrType},
		{"sync yes", head + "  base: {agentHome: {sync: yes}}\n", ErrType},
		{"sync int", head + "  base: {agentHome: {sync: 1}}\n", ErrType},
		{"replace string", head + "  base: {lifecycle: {replace: no}}\n", ErrType},
		{"extends int", head + "  base: {}\n  b: {extends: 1}\n", ErrType},
		{"extends list", head + "  base: {}\n  b: {extends: [base]}\n", ErrType},
		{"default int", "version: 1\ndefaultProfile: 7\nprofiles:\n  base: {}\n", ErrType},
		{"int key", head + "  base: {tools: {1: required}}\n", ErrType},
		{"bool key", head + "  base: {tools: {true: required}}\n", ErrType},
		{"null key", head + "  base: {tools: {~: required}}\n", ErrType},
		{"complex key", head + "  base:\n    tools:\n      ? [a]\n      : required\n", ErrType},

		// Invalid values.
		{"bad requirement", head + "  base: {tools: {git: maybe}}\n", ErrValue},
		{"requirement case", head + "  base: {tools: {git: Required}}\n", ErrValue},
		{"bad agent requirement", head + "  base: {agents: {claude: yes-please}}\n", ErrValue},
		{"bad server", head + "  base: {t3: {server: always}}\n", ErrValue},
		{"bad revision", head + "  base: {agentHome: {revision: main}}\n", ErrValue},
		{"pinned revision", head + "  base: {agentHome: {revision: 9201878}}\n", ErrType},
		{"bad transport", head + "  base: {network: {transport: wireguard}}\n", ErrValue},
		{"bad scope", head + "  base: {t3: {server: required, mesh: {peers: a, scope: admin}}}\n", ErrValue},
		{"bad os", head + "  base: {platform: {os: windows}}\n", ErrValue},
		{"profile name upper", head + "  base: {}\n  Dev: {}\n", ErrValue},
		{"profile name space", head + "  base: {}\n  \"dev env\": {}\n", ErrValue},
		{"profile name long", head + "  base: {}\n  " + strings.Repeat("a", 64) + ": {}\n", ErrValue},
		{"tool name path", head + "  base: {tools: {\"/usr/bin/git\": required}}\n", ErrValue},
		{"tool name shell", head + "  base: {tools: {\"git; rm -rf /\": required}}\n", ErrValue},
		{"agent name dot", head + "  base: {agents: {claude.code: required}}\n", ErrValue},
		{"cpa url", head + "  base: {integrations: {cpa: \"https://cpa.example/v1\"}}\n", ErrValue},
		{"peers path", head + "  base: {t3: {server: required, mesh: {peers: ../all, scope: auto}}}\n", ErrValue},
		{"default bad name", "version: 1\ndefaultProfile: \"../x\"\nprofiles:\n  base: {}\n", ErrValue},
		{"extends bad name", head + "  base: {}\n  b: {extends: \"Base\"}\n", ErrValue},

		// Secrets.
		{"secret top", head + "  base: {}\napiKey: x\n", ErrSecret},
		{"token field", head + "  base: {integrations: {cpa: work, token: abc}}\n", ErrSecret},
		{"password field", head + "  base: {network: {password: abc}}\n", ErrSecret},
		{"auth key", head + "  base: {network: {transport: tailscale, auth_key: tskey-abc}}\n", ErrSecret},
		{"private key", head + "  base: {t3: {private-key: x}}\n", ErrSecret},
		{"credential tool", head + "  base: {tools: {credential-helper: required}}\n", ErrSecret},
		{"secret ref value", head + "  base: {integrations: {cpa: work-token}}\n", ErrSecret},
		{"secret peers value", head + "  base: {t3: {server: required, mesh: {peers: my-secret, scope: auto}}}\n", ErrSecret},

		// YAML features that could hide or amplify content.
		{"anchor", head + "  base: &b {tools: {git: required}}\n  c: {extends: base}\n", ErrUnsafe},
		{"alias", head + "  base: {tools: &t {git: required}}\n  c: {tools: *t}\n", ErrUnsafe},
		{"merge key", head + "  base: {tools: {git: required}}\n  c:\n    <<: {tools: {git: optional}}\n", ErrUnsafe},
		{"explicit str tag", head + "  base: {tools: {git: !!str required}}\n", ErrUnsafe},
		{"custom tag", head + "  base: {tools: {git: !cmd required}}\n", ErrUnsafe},
		{"binary tag", head + "  base: {tools: {git: !!binary cmVxdWlyZWQ=}}\n", ErrUnsafe},
		{"tagged key", head + "  base: {tools: {!!str git: required}}\n", ErrUnsafe},
		{"tagged mapping", head + "  base: !!map {}\n", ErrUnsafe},

		// Inheritance.
		{"missing parent", head + "  base: {extends: ghost}\n", ErrNotFound},
		{"self cycle", head + "  base: {extends: base}\n", ErrCycle},
		{"two cycle", head + "  base: {extends: b}\n  b: {extends: base}\n", ErrCycle},
		{"long cycle", head + "  base: {extends: c}\n  b: {extends: base}\n  c: {extends: d}\n  d: {extends: b}\n", ErrCycle},
		{"cycle in unrequested sibling", head + "  base: {}\n  x: {extends: y}\n  y: {extends: x}\n", ErrCycle},
		{"broken unrequested sibling", head + "  base: {}\n  x: {tools: {git: nope}}\n", ErrValue},

		// Cross-field consistency after inheritance.
		{"peers without scope", head + "  base: {t3: {server: required, mesh: {peers: lab}}}\n", ErrMissing},
		{"scope without peers", head + "  base: {t3: {server: required, mesh: {scope: auto}}}\n", ErrMissing},
		{"mesh without server", head + "  base: {t3: {mesh: {peers: lab, scope: auto}}}\n", ErrMissing},
		{"desktop without server", head + "  base: {t3: {desktop: optional}}\n", ErrMissing},
		{"inherited half mesh", head + "  base: {t3: {server: required}}\n  b: {extends: base, t3: {mesh: {scope: auto}}}\n", ErrMissing},
	} {
		t.Run(c.name, func(t *testing.T) {
			_, err := loadString(t, c.yaml, "")
			if err == nil {
				t.Fatal("accepted")
			}
			if !errors.Is(err, c.kind) {
				t.Fatalf("got %v, want kind %v", err, c.kind)
			}
			if !errors.Is(err, ErrInvalid) {
				t.Fatalf("%v does not match ErrInvalid", err)
			}
			var pe *Error
			if !errors.As(err, &pe) || pe.Source != "test.yaml" {
				t.Fatalf("not a sourced *Error: %#v", err)
			}
		})
	}
}

func TestCycleErrorShowsChain(t *testing.T) {
	_, err := loadString(t, head+"  base: {extends: b}\n  b: {extends: c}\n  c: {extends: base}\n", "")
	if err == nil || !strings.Contains(err.Error(), "base -> b -> c -> base") {
		t.Fatalf("got %v", err)
	}
}

func TestErrorsCarryLineAndPath(t *testing.T) {
	_, err := loadString(t, head+"  base:\n    tools:\n      git: maybe\n", "")
	var pe *Error
	if !errors.As(err, &pe) {
		t.Fatalf("got %v", err)
	}
	if pe.Line != 6 || pe.Path != "profiles.base.tools.git" {
		t.Fatalf("line %d path %q", pe.Line, pe.Path)
	}
	if !strings.HasPrefix(err.Error(), "test.yaml:6: profiles.base.tools.git: invalid value") {
		t.Fatalf("message %q", err)
	}
}

func TestErrorsDoNotEchoSecrets(t *testing.T) {
	for _, y := range []string{
		head + "  base: {integrations: {cpa: \"sk-ant-api03-SUPERSECRETVALUE\"}}\n",
		head + "  base: {tools: {\"ghp_SUPERSECRETVALUE1234567890abcdefgh\": required}}\n",
		head + "  base: {tools: {git: \"SUPERSECRETVALUE\"}}\n",
		head + "  base: {network: {tskey-auth-SUPERSECRETVALUE: x}}\n",
		head + "  base: {\"SUPERSECRETVALUE0123456789abcdefghij\": 1}\n",
		head + "  base: {tools: {git: required}}\n  ghost: {extends: \"SUPERSECRETVALUE\"}\n",
		"version: 1\ndefaultProfile: base\nprofiles:\n  base: {tools: {git: \"SUPERSECRETVALUE\n",
	} {
		_, err := loadString(t, y, "")
		if err == nil {
			t.Fatalf("accepted %q", y)
		}
		if strings.Contains(err.Error(), "SUPERSECRET") {
			t.Fatalf("error leaks input: %v", err)
		}
	}
	_, err := loadString(t, head+"  base: {}\n", "SUPERSECRETVALUE")
	if err == nil || strings.Contains(err.Error(), "SUPERSECRET") {
		t.Fatalf("unknown requested name leaked: %v", err)
	}
}

func TestRequestedProfileNotFound(t *testing.T) {
	_, err := Load("", "ghost")
	if !errors.Is(err, ErrNotFound) || !strings.Contains(err.Error(), `"ghost"`) {
		t.Fatalf("got %v", err)
	}
	_, err = Load("", "../base")
	if !errors.Is(err, ErrNotFound) {
		t.Fatalf("got %v", err)
	}
}

func TestQuotedAndBlockStylesAreEquivalent(t *testing.T) {
	a, err := loadString(t, head+"  base:\n    tools:\n      git: required\n    agentHome:\n      sync: true\n", "")
	if err != nil {
		t.Fatal(err)
	}
	b, err := loadString(t, head+"  \"base\": {'tools': {\"git\": 'required'}, agentHome: {sync: True}}\n", "")
	if err != nil {
		t.Fatal(err)
	}
	if a.Digest != b.Digest {
		t.Fatalf("%+v != %+v", a, b)
	}
}

func TestLimits(t *testing.T) {
	var many strings.Builder
	many.WriteString(head + "  base: {}\n")
	for i := 0; i < maxProfiles; i++ {
		many.WriteString("  p" + strings.Repeat("x", i%5) + string(rune('a'+i%26)) + string(rune('a'+i/26)) + ": {}\n")
	}
	if _, err := loadString(t, many.String(), ""); !errors.Is(err, ErrUnsafe) {
		t.Fatalf("too many profiles: %v", err)
	}
	var tools strings.Builder
	tools.WriteString(head + "  base:\n    tools:\n")
	for i := 0; i <= maxEntries; i++ {
		tools.WriteString("      t" + strings.Repeat("a", i/26) + string(rune('a'+i%26)) + ": optional\n")
	}
	if _, err := loadString(t, tools.String(), ""); !errors.Is(err, ErrUnsafe) {
		t.Fatalf("too many tools: %v", err)
	}
	big := []byte(head + "  base: {}\n" + "#" + strings.Repeat("x", MaxFileSize) + "\n")
	if _, err := load(big, "big.yaml", ""); !errors.Is(err, ErrUnsafe) {
		t.Fatalf("oversized: %v", err)
	}
	if _, err := load([]byte(head+"  base: {}\n# \xff\xfe\n"), "bin.yaml", ""); !errors.Is(err, ErrUnsafe) {
		t.Fatalf("invalid utf-8: %v", err)
	}
}

func TestLoadFileSafety(t *testing.T) {
	dir := t.TempDir()
	ok := filepath.Join(dir, "ok.yaml")
	if err := os.WriteFile(ok, []byte(head+"  base: {}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(ok, ""); err != nil {
		t.Fatalf("regular file rejected: %v", err)
	}

	if _, err := Load(filepath.Join(dir, "missing.yaml"), ""); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("missing: %v", err)
	}
	if _, err := Load(dir, ""); !errors.Is(err, ErrUnsafe) {
		t.Fatalf("directory: %v", err)
	}

	big := filepath.Join(dir, "big.yaml")
	if err := os.WriteFile(big, make([]byte, MaxFileSize+1), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(big, ""); !errors.Is(err, ErrUnsafe) {
		t.Fatalf("big: %v", err)
	}

	if runtime.GOOS != "windows" {
		ww := filepath.Join(dir, "ww.yaml")
		if err := os.WriteFile(ww, []byte(head+"  base: {}\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(ww, 0o666); err != nil {
			t.Fatal(err)
		}
		if _, err := Load(ww, ""); !errors.Is(err, ErrUnsafe) {
			t.Fatalf("world-writable: %v", err)
		}
		link := filepath.Join(dir, "link.yaml")
		if err := os.Symlink(ok, link); err != nil {
			t.Fatal(err)
		}
		if _, err := Load(link, ""); err != nil {
			t.Fatalf("symlink to a regular file: %v", err)
		}
	}

	bad := filepath.Join(dir, "bad.yaml")
	if err := os.WriteFile(bad, []byte(head+"  base: {extends: base}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, err := Load(bad, "")
	var pe *Error
	if !errors.As(err, &pe) || pe.Source != bad || !errors.Is(err, ErrCycle) {
		t.Fatalf("file errors must name the file: %v", err)
	}
}

func TestEmbeddedErrorsNameEmbeddedSource(t *testing.T) {
	_, err := Load("", "ghost")
	var pe *Error
	if !errors.As(err, &pe) || pe.Source != EmbeddedSource {
		t.Fatalf("got %v", err)
	}
}

func TestResolvedMapsAreIndependent(t *testing.T) {
	a, err := Load("", "development")
	if err != nil {
		t.Fatal(err)
	}
	a.Tools["git"] = "optional"
	a.Agents["evil"] = "required"
	b, err := Load("", "development")
	if err != nil {
		t.Fatal(err)
	}
	if b.Tools["git"] != "required" || b.Agents["evil"] != "" {
		t.Fatal("mutating a result changed later loads")
	}
	y := head + "  base: {tools: {git: required}}\n  c: {extends: base}\n"
	doc, err := parse([]byte(y), "t")
	if err != nil {
		t.Fatal(err)
	}
	all, err := doc.resolveAll()
	if err != nil {
		t.Fatal(err)
	}
	all["c"].Tools["git"] = "optional"
	if all["base"].Tools["git"] != "required" {
		t.Fatal("child and parent share a map")
	}
}

func TestIsSecret(t *testing.T) {
	for _, s := range []string{"token", "API_KEY", "apiKey", "Api-Key", "client_secret", "Password", "authKey", "auth-key", "privateKey", "ssh.private.key", "credentials", "sessionCookie", "bearer"} {
		if !isSecret(s) {
			t.Errorf("%q not detected", s)
		}
	}
	for _, s := range []string{"git", "node", "docker", "claude", "codex", "work", "approved-executors", "chromium", "author", "keyboard", "monkey"} {
		if isSecret(s) {
			t.Errorf("%q falsely detected", s)
		}
	}
}
