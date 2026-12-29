package fleet

// Native inventory: a Fleet-owned definition or a migration copy.
// Init validates the Fleet definition without opening Agent Home files.
//
// Import copies machines, devices and machineExclusions without loss and
// records a digest of the source. The copy stays inactive until `activate`
// proves parity, including the identity of this machine. While active,
// list, inspect and route read the copy and refuse to answer if the Agent Home
// source changed since the import, so there are never two live writers.
// Rollback only flips the copy back to inactive; the Agent Home files are
// never written by this package.

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"runtime"
	"slices"
	"sort"
	"strings"
	"time"

	"fleet/internal/jsoncheck"
)

// InventoryEnv set to "agent-home" forces the legacy reader without writing anything.
const InventoryEnv = "FLEET_INVENTORY"

const (
	nativeVersion = 1
	keepBackups   = 20
	sourceKind    = "agent-home"
)

var (
	errNativeUnsafe  = errors.New("inventário nativo num caminho inseguro")
	errNativeBusy    = errors.New("outro processo está a escrever o inventário nativo")
	errNativeCorrupt = errors.New("inventário nativo ilegível ou de versão desconhecida")
	errTwoWriters    = errors.New("o Agent Home mudou depois da importação")
	errMode          = errors.New("valor desconhecido em FLEET_INVENTORY")
)

// Migration copies retain historical routing. Fleet definitions may override it.
var defaultRoles = map[string]string{"heavy": "linux-box-1", "desktop": "macbook"}

var backupName = regexp.MustCompile(`^inventory-[0-9]{8}T[0-9]{6}\.[0-9]{9}Z\.json$`)

type nativeSource struct {
	Kind     string    `json:"kind"`
	Digest   string    `json:"digest"`
	Imported time.Time `json:"importedAt"`
}

type nativeDoc struct {
	Version    int                        `json:"version"`
	Active     bool                       `json:"active"`
	Machines   map[string]json.RawMessage `json:"machines"`
	Devices    map[string]json.RawMessage `json:"devices"`
	Exclusions map[string]json.RawMessage `json:"machineExclusions"`
	Roles      map[string]string          `json:"roles"`
	Source     nativeSource               `json:"source"`
}

// sections hold canonical JSON values so byte equality means semantic equality.
type sections struct {
	Machines   map[string]json.RawMessage `json:"machines"`
	Devices    map[string]json.RawMessage `json:"devices"`
	Exclusions map[string]json.RawMessage `json:"machineExclusions"`
}

func (d *nativeDoc) sections() sections {
	return sections{d.Machines, d.Devices, d.Exclusions}
}

func encode(v any, indent bool) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if indent {
		enc.SetIndent("", "  ")
	}
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	if !indent {
		return bytes.TrimRight(buf.Bytes(), "\n"), nil
	}
	return buf.Bytes(), nil
}

func decodeOne(raw []byte, out any, strict bool) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	if strict {
		d.DisallowUnknownFields()
	}
	if err := d.Decode(out); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return errInventory
	}
	return nil
}

func canonical(raw []byte) (json.RawMessage, error) {
	var v any
	if err := decodeOne(raw, &v, false); err != nil {
		return nil, errInventory
	}
	return encode(v, false)
}

// canonObjects parses a JSON object whose values must all be objects.
func canonObjects(raw []byte) (map[string]json.RawMessage, error) {
	var m map[string]json.RawMessage
	if decodeOne(raw, &m, false) != nil || m == nil {
		return nil, errInventory
	}
	return canonValues(m)
}

func canonValues(m map[string]json.RawMessage) (map[string]json.RawMessage, error) {
	out := make(map[string]json.RawMessage, len(m))
	for k, v := range m {
		c, err := canonical(v)
		if err != nil || len(c) == 0 || c[0] != '{' {
			return nil, errInventory
		}
		out[k] = c
	}
	return out, nil
}

func (s sections) digest() string {
	b, _ := encode(s, false)
	sum := sha256.Sum256(b)
	return "sha256:" + hex.EncodeToString(sum[:])
}

// readLegacy reads the shared Agent Home inventory. present is false when
// machines.json does not exist, which means there is no second writer.
func readLegacy(home string) (s sections, present bool, err error) {
	root := filepath.Join(home, ".agents")
	info, err := os.Lstat(root)
	if errors.Is(err, fs.ErrNotExist) {
		return s, false, nil
	}
	if err != nil || !info.IsDir() {
		return s, false, errInventory
	}
	b, err := os.ReadFile(filepath.Join(root, "fleet/machines.json"))
	if errors.Is(err, fs.ErrNotExist) {
		return s, false, nil
	}
	if err != nil {
		return s, false, errInventory
	}
	if s.Machines, err = canonObjects(b); err != nil {
		return s, true, err
	}
	if b, err = os.ReadFile(filepath.Join(root, "fleet/devices.json")); err != nil {
		return s, true, errInventory
	}
	if s.Devices, err = canonObjects(b); err != nil {
		return s, true, err
	}
	s.Exclusions = map[string]json.RawMessage{}
	b, err = os.ReadFile(filepath.Join(root, "config.json"))
	if errors.Is(err, fs.ErrNotExist) {
		return s, true, nil
	}
	var config map[string]json.RawMessage
	if err != nil || decodeOne(b, &config, false) != nil || config == nil {
		return s, true, errInventory
	}
	if raw, ok := config["machineExclusions"]; ok {
		if s.Exclusions, err = canonObjects(raw); err != nil {
			return s, true, err
		}
	}
	return s, true, nil
}

func rolesFor(machines map[string]json.RawMessage) map[string]string {
	roles := map[string]string{}
	for role, name := range defaultRoles {
		if _, ok := machines[name]; ok {
			roles[role] = name
		}
	}
	return roles
}

// typed applies the same checks as the legacy reader plus exclusions.
func (s sections) typed() (Inventory, error) {
	inv := Inventory{Machines: map[string]Machine{}, Devices: map[string]Device{}}
	if s.Machines == nil || s.Devices == nil || s.Exclusions == nil {
		return inv, errInventory
	}
	for name, raw := range s.Machines {
		var m Machine
		if json.Unmarshal(raw, &m) != nil {
			return inv, errInventory
		}
		inv.Machines[name] = m
	}
	for name, raw := range s.Devices {
		var d Device
		if json.Unmarshal(raw, &d) != nil {
			return inv, errInventory
		}
		inv.Devices[name] = d
	}
	if err := inv.validate(); err != nil {
		return inv, err
	}
	for name, raw := range s.Exclusions {
		var spec map[string][]string
		if _, ok := s.Machines[name]; !ok || json.Unmarshal(raw, &spec) != nil {
			return inv, errInventory
		}
		for key, items := range spec {
			if key != "plugins" && key != "harnesses" || items == nil || slices.Contains(items, "") {
				return inv, errInventory
			}
		}
	}
	return inv, nil
}

func (d *nativeDoc) check() (Inventory, error) {
	if d.Version != nativeVersion || (d.Source.Kind != sourceKind && d.Source.Kind != standalone) || !strings.HasPrefix(d.Source.Digest, "sha256:") || d.Source.Imported.IsZero() {
		return Inventory{}, errNativeCorrupt
	}
	inv, err := d.sections().typed()
	if err != nil {
		return inv, err
	}
	if d.Source.Kind == standalone {
		return d.checkStandalone(inv)
	}
	if !reflect.DeepEqual(d.Roles, rolesFor(d.Machines)) {
		return inv, errInventory
	}
	return inv, nil
}

func parseDoc(b []byte) (*nativeDoc, error) {
	var d nativeDoc
	if decodeOne(b, &d, true) != nil || d.Version != nativeVersion || (d.Source.Kind == standalone && !jsoncheck.Unique(b)) {
		return nil, errNativeCorrupt
	}
	var err error
	for _, m := range []*map[string]json.RawMessage{&d.Machines, &d.Devices, &d.Exclusions} {
		if *m == nil {
			return nil, errNativeCorrupt
		}
		if *m, err = canonValues(*m); err != nil {
			return nil, errNativeCorrupt
		}
	}
	if d.Roles == nil {
		return nil, errNativeCorrupt
	}
	return &d, nil
}

type nativePaths struct{ parent, dir, file, backups, lock string }

func pathsFor(home string) nativePaths {
	parent := filepath.Join(home, ".local", "state", "fleet")
	dir := filepath.Join(parent, "inventory")
	return nativePaths{parent, dir, filepath.Join(dir, "inventory.json"), filepath.Join(dir, "backups"), filepath.Join(dir, ".lock")}
}

// NativePath is the private file that holds the native inventory.
func NativePath(home string) string { return pathsFor(home).file }

// private reports whether name exists, failing when it is a link, the wrong
// kind, owned by someone else or open to group or others.
func private(name string, dir bool) (bool, error) {
	fi, err := os.Lstat(name)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil || fi.IsDir() != dir || (!dir && !fi.Mode().IsRegular()) || !ownedByMe(fi) || fi.Mode().Perm()&0o077 != 0 {
		return false, errNativeUnsafe
	}
	return true, nil
}

func secureDir(path string, create bool) (bool, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return false, errNativeUnsafe
	}
	if _, err := os.Lstat(path); errors.Is(err, fs.ErrNotExist) {
		if !create {
			return false, nil
		}
		parent := filepath.Dir(path)
		if real, err := filepath.EvalSymlinks(parent); err != nil || real != parent {
			return false, errNativeUnsafe
		}
		if err := os.Mkdir(path, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
			return false, errNativeUnsafe
		}
	} else if err != nil {
		return false, errNativeUnsafe
	}
	if real, err := filepath.EvalSymlinks(path); err != nil || real != path {
		return false, errNativeUnsafe
	}
	return private(path, true)
}

func readPrivate(path string) ([]byte, error) {
	exists, err := private(path, false)
	if err != nil || !exists {
		return nil, err
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, errNativeUnsafe
	}
	return b, nil
}

// readNative returns nil, nil when no native inventory exists. It never creates anything.
func readNative(home string) (*nativeDoc, error) {
	p := pathsFor(home)
	exists, err := secureDir(p.dir, false)
	if err != nil || !exists {
		return nil, err
	}
	b, err := readPrivate(p.file)
	if err != nil || b == nil {
		return nil, err
	}
	return parseDoc(b)
}

func syncDir(dir string) {
	if f, err := os.Open(dir); err == nil {
		f.Sync()
		f.Close()
	}
}

func writeAtomic(dir, path string, b []byte) error {
	f, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return errNativeUnsafe
	}
	tmp := f.Name()
	ok := false
	defer func() {
		if !ok {
			os.Remove(tmp)
		}
	}()
	if err := f.Chmod(0o600); err != nil {
		f.Close()
		return err
	}
	if _, err := f.Write(b); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	ok = true
	syncDir(dir)
	return nil
}

func stamp(now time.Time) string {
	return now.UTC().Format("20060102T150405.000000000Z")
}

// backup keeps a verbatim copy of the current file before any change.
func (p nativePaths) backup(b []byte, now time.Time) (string, error) {
	if _, err := secureDir(p.backups, true); err != nil {
		return "", err
	}
	name := "inventory-" + stamp(now) + ".json"
	for i := 0; ; i++ {
		f, err := os.OpenFile(filepath.Join(p.backups, name), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
		if errors.Is(err, fs.ErrExist) && i < 1000 {
			now = now.Add(time.Nanosecond)
			name = "inventory-" + stamp(now) + ".json"
			continue
		}
		if err != nil {
			return "", errNativeUnsafe
		}
		_, werr := f.Write(b)
		serr := f.Sync()
		if cerr := f.Close(); werr != nil || serr != nil || cerr != nil {
			os.Remove(f.Name())
			return "", errors.New("cópia de segurança falhou")
		}
		syncDir(p.backups)
		p.prune()
		return name, nil
	}
}

func (p nativePaths) list() ([]string, error) {
	exists, err := secureDir(p.backups, false)
	if err != nil || !exists {
		return []string{}, err
	}
	entries, err := os.ReadDir(p.backups)
	if err != nil {
		return nil, errNativeUnsafe
	}
	names := []string{}
	for _, e := range entries {
		if backupName.MatchString(e.Name()) {
			names = append(names, e.Name())
		}
	}
	sort.Strings(names)
	return names, nil
}

func (p nativePaths) prune() {
	names, err := p.list()
	if err != nil {
		return
	}
	for len(names) > keepBackups {
		os.Remove(filepath.Join(p.backups, names[0]))
		names = names[1:]
	}
}

// update runs change under the writer lock. change gets nil when no copy exists
// and returns nil to leave the file untouched. Returns the backup name, if any.
func update(home string, now time.Time, change func(*nativeDoc) (*nativeDoc, error)) (string, error) {
	p := pathsFor(home)
	if !filepath.IsAbs(home) || filepath.Clean(home) != home {
		return "", errNativeUnsafe
	}
	if err := os.MkdirAll(p.parent, 0o700); err != nil {
		return "", errNativeUnsafe
	}
	if _, err := secureDir(p.dir, true); err != nil {
		return "", err
	}
	release, err := lockFile(p.lock)
	if err != nil {
		return "", err
	}
	defer release()
	old, err := readPrivate(p.file)
	if err != nil {
		return "", err
	}
	var cur *nativeDoc
	if old != nil {
		if cur, err = parseDoc(old); err != nil {
			return "", err
		}
	}
	next, err := change(cur)
	if err != nil || next == nil {
		return "", err
	}
	if _, err := next.check(); err != nil {
		return "", err
	}
	b, err := encode(next, true)
	if err != nil {
		return "", err
	}
	saved := ""
	if old != nil {
		if saved, err = p.backup(old, now); err != nil {
			return "", err
		}
	}
	return saved, writeAtomic(p.dir, p.file, b)
}

func environment(home string) string {
	env, _ := os.ReadFile(filepath.Join(home, ".t3/userdata/environment-id"))
	return strings.TrimSpace(string(env))
}

// registration reads the unpublished local record, refusing links.
func registration(home string) (*Machine, error) {
	path := filepath.Join(home, ".agents/.local/machine.json")
	for _, p := range []string{filepath.Dir(path), path} {
		info, err := os.Lstat(p)
		if os.IsNotExist(err) {
			return nil, nil
		}
		if err != nil || info.Mode()&os.ModeSymlink != 0 {
			return nil, errors.New("registo local inacessível ou redirecionado")
		}
		if p == path {
			local := &Machine{}
			if !info.Mode().IsRegular() || readJSON(path, local) != nil {
				return nil, errInventory
			}
			return local, nil
		}
	}
	return nil, nil
}

// nativeInventory resolves the copy as Live would, whatever its active flag.
func nativeInventory(home, host, alias string, d *nativeDoc) (Inventory, error) {
	inv, err := d.check()
	if err != nil {
		return Inventory{}, err
	}
	if d.Source.Kind == standalone {
		err = inv.identify(host, alias, environment(home), nil)
		if err == nil && inv.Local == "" {
			err = errIdentity
		}
		return inv, err
	}
	s, present, err := readLegacy(home)
	if err != nil {
		return Inventory{}, errInventory
	}
	if present && s.digest() != d.Source.Digest {
		return Inventory{}, errTwoWriters
	}
	local, err := registration(home)
	if err != nil {
		return Inventory{}, err
	}
	err = inv.identify(host, alias, environment(home), local)
	return inv, err
}

func useLegacyOnly() (bool, error) {
	switch os.Getenv(InventoryEnv) {
	case "":
		return false, nil
	case sourceKind:
		return true, nil
	}
	return false, errMode
}

// Sources reported by LiveWithSource.
const (
	SourceAgentHome = "agent-home"
	SourceNative    = "fleet-inventory"
)

// loadAuto keeps the legacy reader unless the native copy was explicitly activated.
func loadAuto(home, host, alias string) (Inventory, error) {
	inv, _, err := loadSource(home, host, alias)
	return inv, err
}

// loadSource decides the reader and reads it in one pass, so the reported
// source always matches the data returned.
func loadSource(home, host, alias string) (Inventory, string, error) {
	legacyOnly, err := useLegacyOnly()
	if err != nil {
		return Inventory{}, "", err
	}
	if legacyOnly {
		inv, err := loadInventory(home, host, alias)
		return inv, SourceAgentHome, err
	}
	d, err := readNative(realHome(home))
	if err != nil {
		return Inventory{}, SourceNative, err
	}
	if d == nil || !d.Active {
		inv, err := loadInventory(home, host, alias)
		return inv, SourceAgentHome, err
	}
	inv, err := nativeInventory(home, host, alias, d)
	return inv, SourceNative, err
}

// realHome resolves a linked home once so the private path checks can be strict.
func realHome(home string) string {
	if real, err := filepath.EvalSymlinks(home); err == nil {
		return real
	}
	return filepath.Clean(home)
}

func localNames() (string, string, error) {
	host, err := os.Hostname()
	if err != nil {
		return "", "", errIdentity
	}
	host, _, _ = strings.Cut(strings.ToLower(host), ".")
	alias := ""
	if runtime.GOOS == "darwin" {
		b, err := output(3*time.Second, "/usr/sbin/scutil", "--get", "LocalHostName")
		if err == nil {
			alias = strings.ToLower(strings.TrimSpace(string(b)))
		}
	}
	return host, alias, nil
}

// Difference names what differs, never the values.
type Difference struct {
	Section string `json:"section"`
	Name    string `json:"name"`
	Change  string `json:"change"`
}

func diff(section string, legacy, native map[string]json.RawMessage) []Difference {
	out := []Difference{}
	for name, v := range legacy {
		if n, ok := native[name]; !ok {
			out = append(out, Difference{section, name, "missing_native"})
		} else if !bytes.Equal(v, n) {
			out = append(out, Difference{section, name, "changed"})
		}
	}
	for name := range native {
		if _, ok := legacy[name]; !ok {
			out = append(out, Difference{section, name, "missing_agent_home"})
		}
	}
	return out
}

// Parity is the result of comparing the copy with the current Agent Home.
type Parity struct {
	Equal       bool         `json:"equal"`
	AgentHome   string       `json:"agentHome"`
	Differences []Difference `json:"differences"`
	Identity    string       `json:"identity"`
	Local       string       `json:"local,omitempty"`
	Counts      Counts       `json:"counts"`
}

type Counts struct {
	Machines   int `json:"machines"`
	Devices    int `json:"devices"`
	Exclusions int `json:"machineExclusions"`
	Roles      int `json:"roles"`
}

func (d *nativeDoc) counts() Counts {
	return Counts{len(d.Machines), len(d.Devices), len(d.Exclusions), len(d.Roles)}
}

// parity compares sections, roles and the identity resolved by both readers.
func parity(home, host, alias string, d *nativeDoc) Parity {
	r := Parity{AgentHome: "present", Differences: []Difference{}, Identity: "unchecked", Counts: d.counts()}
	if d.Source.Kind == standalone {
		r.AgentHome = "not_used"
		inv, err := nativeInventory(home, host, alias, d)
		if err != nil {
			r.Identity = "invalid"
			return r
		}
		r.Identity = "native_only"
		r.Local = inv.Local
		r.Equal = true
		return r
	}
	s, present, err := readLegacy(home)
	switch {
	case err != nil:
		r.AgentHome = "invalid"
		return r
	case !present:
		r.AgentHome = "absent"
	default:
		r.Differences = append(r.Differences, diff("machines", s.Machines, d.Machines)...)
		r.Differences = append(r.Differences, diff("devices", s.Devices, d.Devices)...)
		r.Differences = append(r.Differences, diff("machineExclusions", s.Exclusions, d.Exclusions)...)
		if !reflect.DeepEqual(rolesFor(s.Machines), d.Roles) {
			r.Differences = append(r.Differences, Difference{"roles", "*", "changed"})
		}
		if len(r.Differences) == 0 && s.digest() != d.Source.Digest {
			r.Differences = append(r.Differences, Difference{"source", "digest", "changed"})
		}
	}
	sort.Slice(r.Differences, func(a, b int) bool {
		x, y := r.Differences[a], r.Differences[b]
		return x.Section+"\x00"+x.Name < y.Section+"\x00"+y.Name
	})
	native, nerr := nativeInventory(home, host, alias, d)
	switch {
	case errors.Is(nerr, errIdentity):
		r.Identity = "conflict"
	case nerr != nil && !errors.Is(nerr, errTwoWriters):
		r.Identity = "native_invalid"
	case !present:
		if nerr == nil {
			r.Identity = "native_only"
			r.Local = native.Local
		}
	default:
		legacy, lerr := loadInventory(home, host, alias)
		switch {
		case lerr != nil:
			r.Identity = "agent_home_invalid"
		case nerr != nil:
			r.Identity = "unchecked"
		case reflect.DeepEqual(legacy, native):
			r.Identity = "equal"
			r.Local = native.Local
		default:
			r.Identity = "different"
		}
	}
	r.Equal = len(r.Differences) == 0 && (r.Identity == "equal" || r.Identity == "native_only")
	return r
}

func importDoc(home string, now time.Time) (*nativeDoc, error) {
	s, present, err := readLegacy(home)
	if err != nil {
		return nil, err
	}
	if !present {
		return nil, errNoAgentHome
	}
	if _, err := s.typed(); err != nil {
		return nil, err
	}
	return &nativeDoc{
		Version: nativeVersion, Machines: s.Machines, Devices: s.Devices, Exclusions: s.Exclusions,
		Roles: rolesFor(s.Machines), Source: nativeSource{sourceKind, s.digest(), now.UTC()},
	}, nil
}

var errNoAgentHome = errors.New("inventário do Agent Home inexistente")

// exportFiles renders Agent Home files. machine-exclusions.json holds the
// value of config.json's machineExclusions so it can be merged by hand.
func exportFiles(d *nativeDoc) (map[string][]byte, error) {
	files := map[string][]byte{}
	for name, v := range map[string]any{"machines.json": d.Machines, "devices.json": d.Devices, "machine-exclusions.json": d.Exclusions} {
		b, err := encode(v, true)
		if err != nil {
			return nil, err
		}
		files[name] = b
	}
	return files, nil
}

func within(path, root string) bool {
	rel, err := filepath.Rel(root, path)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

// writeExport creates a new private directory. It refuses anything inside
// ~/.agents so the export can never become a second writer.
func writeExport(home, to string, files map[string][]byte) error {
	if !filepath.IsAbs(to) || filepath.Clean(to) != to {
		return errExportPath
	}
	parent, err := filepath.EvalSymlinks(filepath.Dir(to))
	if err != nil {
		return errExportPath
	}
	target := filepath.Join(parent, filepath.Base(to))
	agents := filepath.Join(home, ".agents")
	if real, err := filepath.EvalSymlinks(agents); err == nil {
		agents = real
	}
	if within(target, agents) || within(to, filepath.Join(home, ".agents")) {
		return errExportPath
	}
	if err := os.Mkdir(target, 0o700); err != nil {
		return errExportPath
	}
	for name, b := range files {
		f, err := os.OpenFile(filepath.Join(target, name), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
		if err != nil {
			return errExportPath
		}
		_, werr := f.Write(b)
		if cerr := f.Close(); werr != nil || cerr != nil {
			return fmt.Errorf("exportação incompleta")
		}
	}
	return nil
}

var errExportPath = errors.New("destino de exportação inválido")
