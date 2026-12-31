package monitoring

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"reflect"
	"regexp"
	"slices"
	"syscall"
	"time"
)

// Rollback is a projection for an older reader. It never evaluates sources,
// sends notifications or restores a whole snapshot over newer observations.
type rollbackPlan struct {
	Capture    string `json:"capture,omitempty"`
	PlanSHA256 string `json:"planSha256,omitempty"`
	Restore    int    `json:"restore"`
	Preserve   int    `json:"preserve"`
	Conflicts  int    `json:"conflicts"`
	Applied    bool   `json:"applied"`
}

var (
	errChanged = errors.New("monitor_rollback_changed")
	errEpisode = errors.New("monitor_episode_changed")
	errExists  = errors.New("monitor_snapshot_exists")
	errSave    = errors.New("monitor_state_unsaved")
	errPublish = errors.New("monitor_rollback_uncertain")
	planHash   = regexp.MustCompile(`^[a-f0-9]{64}$`)
)

func runRollback(args []string, out, errOut io.Writer) int {
	jsonOut := slices.Contains(args, "--json")
	plain := slices.DeleteFunc(slices.Clone(args), func(s string) bool { return s == "--json" })
	var capture, expect string
	p, code, why := rollbackPlan{}, 0, ""
	switch {
	case len(args)-len(plain) > 1:
		code = 2
	case len(plain) == 0:
	case len(plain) == 2 && plain[0] == "--capture" && (plain[1] == "before" || plain[1] == "first"):
		capture = plain[1]
	case len(plain) == 3 && plain[0] == "--apply" && plain[1] == "--expect" && planHash.MatchString(plain[2]):
		expect = plain[2]
	default:
		code = 2
	}
	if code == 2 {
		why = "invalid_arguments"
	} else if err := p.execute(capture, expect); err != nil {
		why = err.Error()
		switch err {
		case errBusy, errChanged, errEpisode, errExists:
			code = 3
		default:
			code = 4
		}
	}
	status, reasons := "ok", []reason{}
	if code != 0 {
		status, reasons = "error", []reason{{Code: why}}
	}
	if jsonOut {
		reply := struct {
			Version int          `json:"version"`
			Command string       `json:"command"`
			Source  string       `json:"source"`
			Status  string       `json:"status"`
			At      time.Time    `json:"observedAt"`
			Data    rollbackPlan `json:"data"`
			Reasons []reason     `json:"reasons"`
		}{1, "monitor rollback", "fleet", status, time.Now().UTC(), p, reasons}
		if json.NewEncoder(out).Encode(reply) != nil {
			return 4
		}
	} else if why == errPublish.Error() {
		fmt.Fprintln(errOut, "Não foi possível confirmar a gravação. Confere o estado antes de repetir.")
	} else if code != 0 {
		fmt.Fprintln(errOut, "Reversão do monitor recusada ·", why)
		if code == 2 {
			fmt.Fprintln(errOut, Usage)
		}
	} else if p.Capture != "" {
		fmt.Fprintln(out, "Cópia privada guardada ·", p.Capture)
	} else {
		fmt.Fprintf(out, "Avisos históricos %d · alertas preservados %d · aplicado %t\nPlano %s\n",
			p.Restore, p.Preserve, p.Applied, p.PlanSHA256)
	}
	return code
}

func (p *rollbackPlan) execute(capture, expect string) error {
	files, unlock, err := openRollback(capture)
	if err != nil {
		return err
	}
	defer unlock()
	if capture == "before" {
		if !legacyState(files.live.st) {
			return errState
		}
	} else {
		if !legacyState(files.before.st) {
			return errState
		}
		first := files.first.st
		if capture == "first" {
			first = files.live.st
		}
		next := p.project(files.before.st, first, files.live.st)
		if p.Conflicts > 0 {
			return errEpisode
		}
		if capture == "" {
			// Bind the reviewed plan to this account, directory and all three
			// exact inputs, including changes outside the historical archives.
			data, err := json.Marshal(next)
			if err != nil || len(data)+1 > maxState {
				return errState
			}
			data = append(data, '\n')
			hash := sha256.New()
			fmt.Fprintf(hash, "fleet.monitor.rollback/v1\x00%d\x00%s\x00", os.Getuid(), files.dir)
			for _, fi := range []os.FileInfo{files.lock, files.before.info, files.first.info, files.live.info} {
				st := fi.Sys().(*syscall.Stat_t)
				fmt.Fprintf(hash, "%d/%d/%d/%d\x00", st.Dev, st.Ino, fi.Mode(), fi.ModTime().UnixNano())
			}
			for _, b := range [][]byte{files.before.raw, files.first.raw, files.live.raw, data} {
				sum := sha256.Sum256(b)
				hash.Write(sum[:])
			}
			p.PlanSHA256 = fmt.Sprintf("%x", hash.Sum(nil))
			if expect == "" {
				return nil
			}
			if expect != p.PlanSHA256 || p.Restore == 0 {
				return errChanged
			}
			if err := files.commit("", data); err != nil {
				return err
			}
			p.Applied = true
			return nil
		}
	}
	if err := files.commit(capture, files.live.raw); err != nil {
		return err
	}
	p.Capture = capture
	return nil
}

func legacyState(s state) bool {
	for _, a := range s.Alerts {
		if a.Code == "release_pending" && (a.Severity == Info || a.Evidence.Reason == "archived_unverified") {
			return false
		}
	}
	return true
}

// The first new reading must be exactly the downgrade of the archived
// warning, including its operation, proof, amount, generation and episode.
func archiveTransition(old, first Alert) bool {
	if old.Notify || old.Unverified != "" || old.Resolution != "" || old.Subject.Kind != "machine" ||
		old.Subject.Generation <= 0 || !idRE.MatchString(old.Subject.Name) ||
		old.Subject.ID != numbered(old.Subject.Name, old.Subject.Generation) ||
		old.Category != "release" || old.Message != rules["release_pending"].message ||
		old.Action.Effect != localRead || old.Action.Avoid != noRelease ||
		!slices.Equal(old.Action.Argv, []string{"fleet", "operation", "get", old.Evidence.Operation, "--json"}) ||
		old.Evidence.Stage != "cleanup_pending" || !idRE.MatchString(old.Evidence.Operation) ||
		len(old.Evidence.Codes) != 0 || old.Occurrences < 1 || old.FirstSeen.IsZero() ||
		old.Changed.Before(old.FirstSeen) || old.LastSeen.Before(old.Changed) ||
		first.LastSeen.Before(old.LastSeen) || len(first.Evidence.Codes) != 1 ||
		(first.Evidence.Codes[0] != "release_proof_missing" && first.Evidence.Codes[0] != "identity_incomplete") {
		return false
	}
	if held, ok := old.Evidence.Values["heldCents"]; !ok || held < 0 || len(old.Evidence.Values) != 1 {
		return false
	}
	want := old
	want.LastSeen, want.Changed, want.Change = first.LastSeen, first.LastSeen, "deescalated"
	want.Severity, want.Message = Info, archiveNote
	want.Evidence.Reason, want.Evidence.Codes = "archived_unverified", first.Evidence.Codes
	want.Action.Argv = []string{"fleet", "operation", "releases", "--json"}
	return reflect.DeepEqual(want, first)
}

func (p *rollbackPlan) project(before, first, live state) state {
	next := live.clone()
	for id, old := range before.Alerts {
		if old.Code != "release_pending" || old.Source != "operations" || old.State != stateActive ||
			old.Severity != Warning || old.Evidence.Reason != "archived" || !old.Announced {
			continue
		}
		initial, ok := first.Alerts[id]
		if !ok || initial.State != stateActive || initial.Severity != Info || initial.Occurrences > old.Occurrences {
			continue
		}
		if !archiveTransition(old, initial) {
			p.Conflicts++
			continue
		}
		current, found := live.Alerts[id]
		if !found {
			p.Conflicts++
			continue
		}
		if current.State == stateResolved || current.State == stateUnverified ||
			current.Occurrences > initial.Occurrences || current.Severity != Info {
			continue
		}
		want := initial
		if current.LastSeen.After(initial.LastSeen) {
			want.LastSeen, want.Change = current.LastSeen, "unchanged"
		}
		if !reflect.DeepEqual(current, want) {
			p.Conflicts++
			continue
		}
		old.LastSeen, old.Changed, old.Change = current.LastSeen, current.Changed, "unchanged"
		next.Alerts[id] = old
		p.Restore++
	}
	p.Preserve = len(live.Alerts) - p.Restore
	return next
}
