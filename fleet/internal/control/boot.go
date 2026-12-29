package control

import "slices"

const recoverIfRebooted = "recover-if-rebooted"

// acceptBoot runs inside the transaction that accepts a successful provider
// reply, before replacing the machine's last known boot. A session and its
// files can survive a new Linux boot while its services and links do not.
func (e *Engine) acceptBoot(s *State, o *Operation, m *Machine, action string, r Reply) bool {
	changed := m.BootID != "" && r.BootID != "" && m.BootID != r.BootID
	switch action {
	case "observe":
		if !changed {
			return true
		}
		// A page observation cannot acknowledge a new boot on behalf of wake.
		if m.Phase == "ready" {
			m.Phase = "degraded"
		}
		m.Observed, m.Reason = e.now(), "boot_changed"
		// In particular, never turn a busy session into an idle candidate.
		if !r.Verified && r.Reason != "idle" && r.Reason != "" {
			m.Reason = r.Reason
		}
		invalidateBootLinks(s, m.Name)
		o.Pending = nil
		o.set("failed", m.Reason, m.Observed)
		return false
	case "wake", "recover", "verify":
	default:
		return true
	}
	waking := len(o.Steps) > 0 && o.Steps[0] == "wake"
	bound := waking || o.Action == "recover"
	if bound && (r.BootID == "" || r.ExternalID == "" || r.EnvironmentID == "" ||
		m.ExternalID == "" || m.EnvironmentID == "") ||
		changed && (action == "verify" || action == "recover" && waking) {
		m.Phase = "quarantined"
		o.set("uncertain", "identity_mismatch", e.now())
		return false
	}
	if action == "wake" {
		changed = changed || r.Reason == "rebooted"
		// Resolve the conditional plan exactly once. An interrupted repair
		// has a normal recover request ID and follows check_recover.
		i := o.Index + 1
		if i < len(o.Steps) && o.Steps[i] == recoverIfRebooted {
			if changed && m.Profile.AutoRecover && o.Resolved.AutoRecover {
				o.Steps[i] = "recover"
			} else {
				o.Steps = slices.Delete(o.Steps, i, i+1)
			}
		}
	}
	if changed {
		o.BootChanged = true
		invalidateBootLinks(s, m.Name)
	}
	return true
}

func invalidateBootLinks(s *State, name string) {
	for key, link := range s.Links {
		if related(link, name) {
			link.Verified = false
			s.Links[key] = link
		}
	}
}
