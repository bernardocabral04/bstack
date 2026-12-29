package executor

import (
	"bytes"
	"errors"
	"slices"
	"strings"
	"testing"
)

func TestInventoryContract(t *testing.T) {
	if err := inventory("alfa").Validate(); err != nil {
		t.Fatal(err)
	}
	bad := map[string]func(*Inventory){
		"vazio":          func(i *Inventory) { i.Machines = nil },
		"nome reservado": func(i *Inventory) { i.Machines["local"] = i.Machines["alfa"] },
		"nome inválido":  func(i *Inventory) { i.Machines["Alfa"] = i.Machines["alfa"] },
		"host repetido": func(i *Inventory) {
			m := i.Machines["beta"]
			m.Host = "alfa"
			i.Machines["beta"] = m
		},
		"ssh com opção": func(i *Inventory) {
			m := i.Machines["beta"]
			m.SSH = "-oProxyCommand=x"
			i.Machines["beta"] = m
		},
		"sem jobs": func(i *Inventory) {
			m := i.Machines["beta"]
			m.Limits.Jobs = 0
			i.Machines["beta"] = m
		},
		"local fora": func(i *Inventory) { i.Local = "gama" },
		"heavy fora": func(i *Inventory) { i.Heavy = "gama" },
	}
	for name, edit := range bad {
		inv := inventory("alfa")
		edit(&inv)
		if err := inv.Validate(); !errors.Is(err, ErrInventory) {
			t.Errorf("%s: %v", name, err)
		}
		if _, err := New(Config{Inventory: inv, Home: "/h"}); err == nil {
			t.Errorf("%s: New aceitou", name)
		}
	}
}

// An Agent Home entry carries more fields. They are ignored.
func TestDecodeInventoryIgnoresExtraFields(t *testing.T) {
	raw := `{"local":"alfa","heavy":"beta","machines":{
	  "alfa":{"host":"alfa","ssh":"alfa.invalid","environment":"x","t3":{"port":1},"limits":{"reserve_gib":4,"free_disk_gib":10,"load_per_cpu":0.75,"jobs":1}},
	  "beta":{"host":"beta","ssh":"beta.invalid","limits":{"reserve_gib":4,"free_disk_gib":10,"load_per_cpu":0.75,"jobs":2}}}}`
	inv, err := DecodeInventory(strings.NewReader(raw))
	if err != nil || inv.Local != "alfa" || inv.Heavy != "beta" || inv.Machines["beta"].Limits.Jobs != 2 {
		t.Fatalf("%+v %v", inv, err)
	}
	if _, err := DecodeInventory(strings.NewReader("[]")); !errors.Is(err, ErrInventory) {
		t.Fatal(err)
	}
}

func TestParseFlags(t *testing.T) {
	p, err := parseFlags([]string{"x", "--include", "a", "--apply", "--include=b c", "--", "--omit"}, []string{"--apply"}, []string{"--include", "--omit"})
	if err != nil || !slices.Equal(p.pos, []string{"x", "--omit"}) || !p.bools["--apply"] || !slices.Equal(p.lists["--include"], []string{"a", "b c"}) {
		t.Fatalf("%+v %v", p, err)
	}
	for _, args := range [][]string{{"--app"}, {"--include"}, {"-x"}} {
		if _, err := parseFlags(args, []string{"--apply"}, []string{"--include"}); err == nil {
			t.Errorf("%q aceite", args)
		}
	}
}

func TestCommandArguments(t *testing.T) {
	e, err := New(Config{Inventory: inventory("alfa"), Home: "/h", Resources: idle})
	if err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{
		{"list"}, {"sync", "beta", "/r"}, {"sync", "beta", "/r", "--kind", "tudo"}, {"sync", "gama", "/r", "--kind", "edit"},
		{"collect"}, {"finish", "a", "b"}, {"gc"}, {"gc", "gama"}, {"gc", "local", "--force"},
	} {
		var out, errOut bytes.Buffer
		if code := e.Main(args, nil, &out, &errOut); code != 2 || out.Len() != 0 {
			t.Errorf("%q: %d %q", args, code, errOut.String())
		}
	}
	var out bytes.Buffer
	if code := e.Main([]string{"collect", "--help"}, nil, &out, &out); code != 0 || !strings.Contains(out.String(), "uso:") {
		t.Fatal(out.String())
	}
}

func TestSplitLinesLikePython(t *testing.T) {
	got := splitLines([]byte("a\r\nb\rc\n\nd"))
	want := []string{"a", "b", "c", "", "d"}
	if len(got) != len(want) {
		t.Fatalf("%q", got)
	}
	for i := range got {
		if string(got[i]) != want[i] {
			t.Fatalf("%q", got)
		}
	}
}

func TestOriginIdentity(t *testing.T) {
	for url, want := range map[string]string{
		"git@Example.invalid:equipa/projeto.git":       "example.invalid/equipa/projeto",
		"https://example.invalid/equipa/projeto":       "example.invalid/equipa/projeto",
		"ssh://git@example.invalid/equipa/projeto.git": "example.invalid/equipa/projeto",
	} {
		m := originURL.FindStringSubmatch(url)
		if m == nil || strings.ToLower(m[1])+"/"+strings.TrimSuffix(m[2], ".git") != want {
			t.Errorf("%s: %q", url, m)
		}
	}
	for _, url := range []string{"https://user:pw@example.invalid/a", "file:///tmp/x", "/tmp/x", "http://example.invalid/a"} {
		if originURL.MatchString(url) {
			t.Errorf("%s aceite", url)
		}
	}
}
