package executor

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
)

// Verification is scoped to an existing admission channel. No checkout,
// executable digest or command is added to the durable receipt protocol.
type PoolVerification struct {
	Verify         int              `json:"verify"`
	Query          PoolReceiptQuery `json:"query"`
	Dir            string           `json:"dir,omitempty"`
	CheckoutSHA256 string           `json:"checkoutSha256,omitempty"`
	DrainOutput    bool             `json:"drainOutput,omitempty"`
}

// PoolReceiver is the remote installation's statement on that connection.
// Compare it to the independently approved values, never use it to pick pins.
type PoolReceiver struct {
	FleetSHA256    string `json:"fleetSha256"`
	Head           string `json:"head,omitempty"`
	CheckoutSHA256 string `json:"checkoutSha256,omitempty"`
	DrainOutput    bool   `json:"drainOutput,omitempty"`
}

type PoolVerifiedReply struct {
	Receipt  PoolReceipt  `json:"receipt"`
	Receiver PoolReceiver `json:"receiver"`
}

var ErrPoolReceiverMismatch = errors.New("A instalação ou a revisão do recetor diverge da aprovação.")

func ValidReceiverDigest(value string) bool { return poolIntent.MatchString(value) }

func ValidCheckoutHead(value string) bool {
	return (len(value) == 40 || len(value) == 64) && objectID.MatchString(value)
}

// Digest binds the normalized origin, relative directory and revision without
// exposing the repository URL in the admission probe or the plan.
func (c PoolCheckout) Digest() string {
	b, _ := json.Marshal(c)
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

func (v PoolVerification) Valid() bool {
	if v.Verify != 1 || !v.Query.Valid() {
		return false
	}
	if v.Dir == "" {
		return v.CheckoutSHA256 == ""
	}
	return validCheckoutDir(v.Dir) && poolIntent.MatchString(v.CheckoutSHA256)
}

func (v PoolVerification) Matches(c *PoolCheckout) bool {
	if c == nil {
		return v.Dir == "" && v.CheckoutSHA256 == ""
	}
	return c.Dir == v.Dir && ValidCheckoutHead(c.Head) && v.CheckoutSHA256 == c.Digest()
}

// An exact response prevents an ordinary acknowledgement from silently
// downgrading an operator's request for receiver verification.
func decodeVerifiedReply(b []byte, q PoolReceiptQuery, expected PoolReceiver) (PoolReceipt, error) {
	var response PoolVerifiedReply
	if len(b) > poolReceiptLimit || json.Unmarshal(b, &response) != nil ||
		!response.Receipt.Valid() || response.Receipt.PoolReceiptQuery != q {
		return PoolReceipt{}, errPoolReceipt
	}
	encoded, err := json.Marshal(response)
	if err != nil || !bytes.Equal(b, encoded) {
		return PoolReceipt{}, errPoolReceipt
	}
	if response.Receipt.State == "missing" && response.Receiver != expected {
		return PoolReceipt{}, ErrPoolReceiverMismatch
	}
	return response.Receipt, nil
}

func (e *Executor) OpenVerifiedPoolAdmission(ctx context.Context, req PoolRequest, fleetSHA256 string) (PoolReceipt, *PoolAdmission, error) {
	v := PoolVerification{Verify: 1, Query: req.ReceiptQuery(), DrainOutput: req.DrainOutput}
	want := PoolReceiver{FleetSHA256: fleetSHA256, DrainOutput: req.DrainOutput}
	if req.Checkout != nil {
		v.Dir, v.CheckoutSHA256 = req.Checkout.Dir, req.Checkout.Digest()
		want.Head, want.CheckoutSHA256 = req.Checkout.Head, v.CheckoutSHA256
	}
	if !ValidReceiverDigest(fleetSHA256) || req.Home != (req.Checkout == nil) || !v.Valid() || !v.Matches(req.Checkout) {
		return PoolReceipt{}, nil, errPoolReceipt
	}
	return e.openPoolAdmission(ctx, v.Query, v, &want)
}
