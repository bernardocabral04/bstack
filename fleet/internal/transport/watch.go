package transport

// Reconcile checks pending receipts, including incomplete cancellations. It
// never calls Send or takes work from a queue. Recover reopens each record
// under the writer lock so a concurrent revocation cannot be overwritten.
func (h Home) Reconcile() ([]Result, Result) {
	items, top := h.List()
	if top.Status != "ok" {
		return nil, top
	}
	out := []Result{}
	for _, item := range items {
		r := item.Record
		if r == nil || item.Reason == "record_insecure" || quarantined(r.State) {
			out = append(out, item)
			top = fail("blocked", "manual_review")
			continue
		}
		if terminal(r.Remote) {
			continue
		}
		result, err := h.Recover(r.RequestID)
		if err != nil {
			result = fail("failed", "invalid_record")
		}
		out = append(out, result)
		if result.Status != "ok" {
			top = fail(result.Status, "reconciliation_incomplete")
		}
	}
	return out, top
}
