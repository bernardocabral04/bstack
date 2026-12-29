package control

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync/atomic"
	"time"

	"fleet/internal/transport"
)

// TransportHomeEnv opts a manager daemon into transport recovery. Unset
// leaves the daemon exactly as before.
const TransportHomeEnv = "FLEET_DAEMON_TRANSPORT_HOME"

var (
	// ErrTransportBlocked: unsafe configuration, quarantine or divergence.
	ErrTransportBlocked = errors.New("transport_recovery_blocked")
	// ErrTransportUncertain: a listed request is not yet accounted for.
	ErrTransportUncertain = errors.New("transport_recovery_uncertain")
	errUnconfirmedGrant   = errors.New("coordinator_unconfirmed")
)

// daemonTransport resolves the opt-in home and refuses a bad configuration
// before any election, without calling a queue.
func daemonTransport() (*transport.Home, error) {
	d, ok := os.LookupEnv(TransportHomeEnv)
	if !ok {
		return nil, nil
	}
	if d == "" || !filepath.IsAbs(d) || filepath.Clean(d) != d {
		return nil, fmt.Errorf("%w: %s", ErrPolicy, "transport_home_insecure")
	}
	h := transport.Home{Dir: d}
	if _, _, why := h.Preflight(); why != "" {
		return nil, fmt.Errorf("%w: %s", ErrPolicy, why)
	}
	return &h, nil
}

// confirmation tracks the last exchange that proved this writer still holds
// the grant. Pulses run on their own goroutine, so a slow adapter call never
// delays them; the pass only checks the timestamp between requests.
type confirmation struct{ at atomic.Int64 }

func (c *confirmation) mark() { c.at.Store(time.Now().UnixNano()) }
func (c *confirmation) fresh(ttl time.Duration) bool {
	return time.Since(time.Unix(0, c.at.Load())) < ttl*2/3
}

// transportPass reconciles the requests listed in recovery.json while this
// process is the elected manager. Ambiguity never leads to a send: an
// uncertain pass is retried on the next cycle, or fails with --once.
func (e *Engine) transportPass(run context.Context, h *transport.Home, ttl time.Duration, held *confirmation, once bool) error {
	rep, err := h.RecoverListed(func() error {
		if err := run.Err(); err != nil {
			return err
		}
		if !held.fresh(ttl) {
			return errUnconfirmedGrant
		}
		return nil
	})
	if err != nil {
		if run.Err() != nil {
			return nil // ownership lost or shutdown: the manager loop handles it
		}
		rep.Status, rep.Reason = "uncertain", err.Error()
	}
	if h.SaveRecoveryReport(rep) != nil {
		return fmt.Errorf("%w: %s", ErrTransportBlocked, "recovery_status_unwritable")
	}
	switch rep.Status {
	case "ok":
		return nil
	case "blocked":
		return fmt.Errorf("%w: %s", ErrTransportBlocked, rep.Reason)
	}
	if once {
		return fmt.Errorf("%w: %s", ErrTransportUncertain, rep.Reason)
	}
	return nil
}

// legacyTransport refuses the opt-in without a manager grant: the legacy
// owner check has no independent heartbeat to keep exclusion during slow calls.
func legacyTransport() error {
	if _, ok := os.LookupEnv(TransportHomeEnv); ok {
		return fmt.Errorf("%w: %s", ErrPolicy, "transport_requires_manager")
	}
	return nil
}
