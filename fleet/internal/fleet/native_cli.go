package fleet

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const InventoryUsage = `fleet inventory init FICHEIRO [--dry-run]
fleet inventory status
fleet inventory import [--dry-run]
fleet inventory verify
fleet inventory activate
fleet inventory rollback
fleet inventory export [--to PASTA_NOVA]
fleet inventory backups
fleet inventory restore CÓPIA

Opções: --json, --help
FLEET_INVENTORY=agent-home força a leitura do Agent Home sem escrever nada.`

var (
	errNotImported   = errors.New("inventário nativo inexistente")
	errActive        = errors.New("inventário nativo ativo")
	errParity        = errors.New("inventário nativo diferente do Agent Home")
	errUnknownBackup = errors.New("cópia de segurança desconhecida")
	errArgs          = errors.New("argumentos inválidos")
)

// Test seams.
var (
	inventoryNames = localNames
	inventoryNow   = time.Now
)

type inventoryResult struct {
	Version int       `json:"version"`
	Command string    `json:"command"`
	Source  string    `json:"source"`
	Status  string    `json:"status"`
	At      time.Time `json:"observedAt"`
	Data    any       `json:"data"`
	Reasons []Reason  `json:"reasons"`
	Next    string    `json:"nextAction,omitempty"`
}

type inventoryOptions struct {
	sub, arg, to    string
	json, dry, help bool
}

func parseInventory(args []string) (inventoryOptions, bool) {
	var o inventoryOptions
	var pos []string
	for len(args) > 0 {
		a := args[0]
		args = args[1:]
		switch a {
		case "--json":
			o.json = true
		case "--dry-run":
			o.dry = true
		case "--help", "-h":
			o.help = true
		case "--to":
			if len(args) == 0 || o.to != "" || args[0] == "" || strings.HasPrefix(args[0], "-") {
				return o, false
			}
			o.to, args = args[0], args[1:]
		default:
			if strings.HasPrefix(a, "-") {
				return o, false
			}
			pos = append(pos, a)
		}
	}
	if o.help {
		return o, true
	}
	if len(pos) == 0 || len(pos) > 2 {
		return o, false
	}
	o.sub = pos[0]
	if len(pos) == 2 {
		o.arg = pos[1]
	}
	if o.dry && o.sub != "import" && o.sub != "init" || o.to != "" && o.sub != "export" {
		return o, false
	}
	switch o.sub {
	case "status", "import", "verify", "activate", "rollback", "export", "backups":
		return o, o.arg == ""
	case "init", "restore":
		return o, o.arg != ""
	}
	return o, false
}

type failure struct {
	code, next string
	exit       int
}

func classify(err error) failure {
	switch {
	case errors.Is(err, errArgs):
		return failure{"invalid_arguments", "", 2}
	case errors.Is(err, errUnknownBackup):
		return failure{"unknown_backup", "backups", 2}
	case errors.Is(err, errExportPath):
		return failure{"invalid_export_path", "", 2}
	case errors.Is(err, errMode):
		return failure{"invalid_mode", "", 2}
	case errors.Is(err, errNativeBusy):
		return failure{"busy", "retry", 3}
	case errors.Is(err, errNotImported):
		return failure{"not_imported", "import", 3}
	case errors.Is(err, errActive):
		return failure{"active_inventory", "rollback", 3}
	case errors.Is(err, errParity):
		return failure{"parity_failed", "verify", 3}
	case errors.Is(err, errTwoWriters):
		return failure{"agent_home_changed", "rollback", 3}
	case errors.Is(err, errNativeUnsafe):
		return failure{"unsafe_path", "", 4}
	case errors.Is(err, errNativeCorrupt):
		return failure{"corrupt_native", "rollback", 4}
	case errors.Is(err, errNoAgentHome):
		return failure{"agent_home_missing", "", 4}
	case errors.Is(err, errIdentity):
		return failure{"identity_conflict", "", 4}
	case errors.Is(err, errInventory):
		return failure{"invalid_inventory", "", 4}
	}
	return failure{"write_failed", "", 4}
}

// InventoryStatus describes which reader list, inspect and route use now.
type InventoryStatus struct {
	Path      string     `json:"path"`
	Exists    bool       `json:"exists"`
	Active    bool       `json:"active"`
	Kind      string     `json:"kind,omitempty"`
	Effective string     `json:"effective"`
	Override  bool       `json:"override"`
	Digest    string     `json:"digest,omitempty"`
	Imported  *time.Time `json:"importedAt,omitempty"`
	Counts    *Counts    `json:"counts,omitempty"`
	Backups   int        `json:"backups"`
}

type importReport struct {
	Action string `json:"action"`
	DryRun bool   `json:"dryRun"`
	Digest string `json:"digest"`
	Counts Counts `json:"counts"`
	Backup string `json:"backup,omitempty"`
}

type changeReport struct {
	Action string  `json:"action"`
	Backup string  `json:"backup,omitempty"`
	Parity *Parity `json:"parity,omitempty"`
}

type exportReport struct {
	Path  string   `json:"path"`
	Files []string `json:"files"`
}

// InventoryCommand runs `fleet inventory <args>`. Exit codes follow the
// queries: 2 arguments, 3 refused by state, 4 invalid data or I/O.
func InventoryCommand(args []string, out, errOut io.Writer) int {
	o, ok := parseInventory(args)
	r := inventoryResult{Version: 1, Command: strings.TrimSpace("inventory " + o.sub), Source: "fleet-inventory", Status: "ok", At: inventoryNow().UTC(), Reasons: []Reason{}}
	var code int
	switch {
	case !ok:
		code = r.fail(errArgs)
	case o.help:
		r.Command = "inventory help"
		r.Data = InventoryUsage
	default:
		if home, err := os.UserHomeDir(); err != nil || !filepath.IsAbs(home) {
			code = r.fail(errNativeUnsafe)
		} else {
			code = runInventory(o, realHome(home), &r)
		}
	}
	if o.json {
		if err := json.NewEncoder(out).Encode(r); err != nil {
			return 4
		}
		return code
	}
	if code != 0 {
		msg := r.Reasons[0].Code
		if r.Next != "" {
			msg += " · próximo passo: fleet inventory " + r.Next
		}
		fmt.Fprintln(errOut, msg)
		if code == 2 && r.Reasons[0].Code == "invalid_arguments" {
			fmt.Fprintln(errOut, InventoryUsage)
		}
		if p, ok := r.Data.(Parity); ok {
			renderParity(errOut, p)
		}
		return code
	}
	renderInventory(out, o, r)
	return 0
}

func (r *inventoryResult) fail(err error) int {
	f := classify(err)
	r.Status = "error"
	r.Reasons = []Reason{{Code: f.code}}
	r.Next = f.next
	return f.exit
}

func runInventory(o inventoryOptions, home string, r *inventoryResult) int {
	now := inventoryNow()
	switch o.sub {
	case "status":
		s, err := inventoryStatus(home)
		r.Data = s
		if err != nil {
			return r.fail(err)
		}
	case "init", "import":
		var rep importReport
		var err error
		if o.sub == "init" {
			rep, err = initInventory(home, o.arg, o.dry, now)
		} else {
			rep, err = importInventory(home, o.dry, now)
		}
		r.Data = rep
		if err != nil {
			return r.fail(err)
		}
	case "verify":
		d, err := readNative(home)
		if err == nil && d == nil {
			err = errNotImported
		}
		if err != nil {
			return r.fail(err)
		}
		host, alias, err := inventoryNames()
		if err != nil {
			return r.fail(err)
		}
		p := parity(home, host, alias, d)
		r.Data = p
		if !p.Equal {
			return r.fail(errParity)
		}
	case "activate":
		rep, err := activateInventory(home, now)
		r.Data = rep
		if err != nil {
			if rep.Parity != nil {
				r.Data = *rep.Parity
			}
			return r.fail(err)
		}
	case "rollback":
		rep, err := rollbackInventory(home, now)
		r.Data = rep
		if err != nil {
			return r.fail(err)
		}
	case "backups":
		names, err := pathsFor(home).list()
		r.Data = map[string][]string{"backups": names}
		if err != nil {
			return r.fail(err)
		}
	case "restore":
		rep, err := restoreInventory(home, o.arg, now)
		r.Data = rep
		if err != nil {
			return r.fail(err)
		}
	case "export":
		d, err := readNative(home)
		if err == nil && d == nil {
			err = errNotImported
		}
		if err == nil {
			_, err = d.check()
		}
		if err != nil {
			return r.fail(err)
		}
		if d.Source.Kind == standalone {
			if o.to != "" {
				return r.fail(errArgs)
			}
			r.Data = definition{d.Machines, d.Devices, d.Roles}
			return 0
		}
		if o.to == "" {
			r.Data = d.sections()
			return 0
		}
		files, err := exportFiles(d)
		if err == nil {
			err = writeExport(home, o.to, files)
		}
		if err != nil {
			return r.fail(err)
		}
		r.Data = exportReport{o.to, []string{"devices.json", "machine-exclusions.json", "machines.json"}}
	}
	return 0
}

func inventoryStatus(home string) (InventoryStatus, error) {
	p := pathsFor(home)
	s := InventoryStatus{Path: p.file, Effective: SourceAgentHome}
	legacyOnly, err := useLegacyOnly()
	if err != nil {
		s.Effective = "error"
		return s, err
	}
	s.Override = legacyOnly
	names, err := p.list()
	if err != nil {
		s.Effective = "error"
		return s, err
	}
	s.Backups = len(names)
	d, err := readNative(home)
	if err != nil {
		if !legacyOnly {
			s.Effective = "error"
		}
		return s, err
	}
	if d == nil {
		return s, nil
	}
	s.Kind = d.Source.Kind
	c := d.counts()
	s.Exists, s.Active, s.Digest, s.Imported, s.Counts = true, d.Active, d.Source.Digest, &d.Source.Imported, &c
	if !d.Active || legacyOnly {
		return s, nil
	}
	s.Effective = SourceNative
	host, alias, err := inventoryNames()
	if err == nil {
		_, err = nativeInventory(home, host, alias, d)
	}
	if err != nil {
		s.Effective = "error"
	}
	return s, err
}

func importInventory(home string, dry bool, now time.Time) (importReport, error) {
	rep := importReport{DryRun: dry}
	next, err := importDoc(home, now)
	if err != nil {
		return rep, err
	}
	return stageInventory(home, next, dry, now)
}

func stageInventory(home string, next *nativeDoc, dry bool, now time.Time) (importReport, error) {
	rep := importReport{DryRun: dry}
	rep.Digest, rep.Counts = next.Source.Digest, next.counts()
	decide := func(cur *nativeDoc) (*nativeDoc, error) {
		switch {
		case cur == nil:
			rep.Action = "create"
		case cur.Source.Kind == standalone && next.Source.Kind == standalone && cur.Source.Digest == next.Source.Digest:
			if _, err := cur.check(); err != nil {
				return nil, err
			}
			rep.Action = "unchanged"
			return nil, nil
		case cur.Active:
			rep.Action = "refused"
			return nil, errActive
		case cur.Source.Kind == sourceKind && cur.Source.Digest == next.Source.Digest && cur.sections().digest() == next.Source.Digest:
			rep.Action = "unchanged"
			return nil, nil
		default:
			rep.Action = "replace"
		}
		return next, nil
	}
	if dry {
		cur, err := readNative(home)
		if err != nil {
			return rep, err
		}
		_, err = decide(cur)
		return rep, err
	}
	var err error
	rep.Backup, err = update(home, now, decide)
	return rep, err
}

func activateInventory(home string, now time.Time) (changeReport, error) {
	var rep changeReport
	host, alias, err := inventoryNames()
	if err != nil {
		return rep, err
	}
	rep.Backup, err = update(home, now, func(cur *nativeDoc) (*nativeDoc, error) {
		if cur == nil {
			return nil, errNotImported
		}
		p := parity(home, host, alias, cur)
		rep.Parity = &p
		if !p.Equal {
			return nil, errParity
		}
		if cur.Active {
			rep.Action = "already_active"
			return nil, nil
		}
		rep.Action = "activated"
		cur.Active = true
		return cur, nil
	})
	return rep, err
}

// rollbackInventory returns reading to Agent Home. It also quarantines a copy
// that can no longer be parsed, since its active flag cannot be trusted.
func rollbackInventory(home string, now time.Time) (changeReport, error) {
	rep := changeReport{Action: "nothing"}
	p := pathsFor(home)
	exists, err := secureDir(p.dir, false)
	if err != nil || !exists {
		return rep, err
	}
	release, err := lockFile(p.lock)
	if err != nil {
		return rep, err
	}
	defer release()
	old, err := readPrivate(p.file)
	if err != nil || old == nil {
		return rep, err
	}
	cur, perr := parseDoc(old)
	if perr == nil && !cur.Active {
		rep.Action = "already_inactive"
		return rep, nil
	}
	if rep.Backup, err = p.backup(old, now); err != nil {
		return rep, err
	}
	if perr != nil {
		if err := os.Remove(p.file); err != nil {
			return rep, errNativeUnsafe
		}
		syncDir(p.dir)
		rep.Action = "quarantined"
		return rep, nil
	}
	cur.Active = false
	b, err := encode(cur, true)
	if err == nil {
		err = writeAtomic(p.dir, p.file, b)
	}
	if err == nil {
		rep.Action = "deactivated"
	}
	return rep, err
}

func restoreInventory(home, name string, now time.Time) (changeReport, error) {
	rep := changeReport{}
	if !backupName.MatchString(name) {
		return rep, errUnknownBackup
	}
	p := pathsFor(home)
	backup, err := update(home, now, func(cur *nativeDoc) (*nativeDoc, error) {
		if cur != nil && cur.Active {
			return nil, errActive
		}
		exists, err := secureDir(p.backups, false)
		if err != nil {
			return nil, err
		}
		var b []byte
		if exists {
			if b, err = readPrivate(filepath.Join(p.backups, name)); err != nil {
				return nil, err
			}
		}
		if b == nil {
			return nil, errUnknownBackup
		}
		d, err := parseDoc(b)
		if err != nil {
			return nil, err
		}
		d.Active = false
		rep.Action = "restored"
		return d, nil
	})
	rep.Backup = backup
	return rep, err
}

func renderParity(w io.Writer, p Parity) {
	if p.AgentHome == "not_used" {
		if p.Equal {
			fmt.Fprintln(w, "Inventário Fleet e identidade T3 confirmados ·", p.Local)
		} else {
			fmt.Fprintln(w, "Verifica a definição Fleet, o anfitrião e o ID do ambiente T3.")
		}
		return
	}
	fmt.Fprintf(w, "Agent Home: %s · identidade: %s\n", p.AgentHome, p.Identity)
	for _, d := range p.Differences {
		fmt.Fprintf(w, "%s · %s · %s\n", d.Section, d.Name, d.Change)
	}
}

func renderInventory(w io.Writer, o inventoryOptions, r inventoryResult) {
	switch v := r.Data.(type) {
	case string:
		fmt.Fprintln(w, v)
	case InventoryStatus:
		state := "sem cópia nativa"
		if v.Exists {
			state = "cópia nativa inativa"
			if v.Active {
				state = "cópia nativa ativa"
			}
		}
		if v.Kind == standalone {
			state += " (autónoma)"
		}
		fmt.Fprintf(w, "Leitura: %s · %s\n%s\nCópias de segurança: %d\n", v.Effective, state, v.Path, v.Backups)
		if v.Override {
			fmt.Fprintln(w, "FLEET_INVENTORY=agent-home força o Agent Home.")
		}
		if v.Counts != nil {
			fmt.Fprintf(w, "Máquinas %d · dispositivos %d · exclusões %d · papéis %d\n", v.Counts.Machines, v.Counts.Devices, v.Counts.Exclusions, v.Counts.Roles)
		}
	case importReport:
		prefix := ""
		if v.DryRun {
			prefix = "Simulação · "
		}
		fmt.Fprintf(w, "%s%s · máquinas %d · dispositivos %d · exclusões %d · papéis %d\n%s\n", prefix, v.Action, v.Counts.Machines, v.Counts.Devices, v.Counts.Exclusions, v.Counts.Roles, v.Digest)
	case Parity:
		if v.AgentHome != "not_used" {
			fmt.Fprintln(w, "Paridade confirmada.")
		}
		renderParity(w, v)
	case changeReport:
		fmt.Fprintln(w, v.Action)
		if v.Backup != "" {
			fmt.Fprintf(w, "Cópia anterior: %s\n", v.Backup)
		}
	case map[string][]string:
		for _, name := range v["backups"] {
			fmt.Fprintln(w, name)
		}
	case exportReport:
		fmt.Fprintf(w, "Exportado para %s\n", v.Path)
	case sections, definition:
		b, _ := encode(v, true)
		w.Write(b)
	}
}
