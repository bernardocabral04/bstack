package profile

import (
	"fmt"
	"maps"
	"strings"
)

// resolveAll resolves every declared profile so that any broken profile in
// the file rejects the whole file.
func (d *document) resolveAll() (map[string]Profile, error) {
	merged := map[string]*raw{}
	for _, name := range d.names {
		if _, err := d.merge(name, merged, nil); err != nil {
			return nil, err
		}
	}
	out := make(map[string]Profile, len(merged))
	for _, name := range d.names {
		p, err := d.finish(name, merged[name])
		if err != nil {
			return nil, err
		}
		out[name] = p
	}
	return out, nil
}

// merge returns the effective profile: maps combine by key and the child's
// scalar values override the parent's.
func (d *document) merge(name string, done map[string]*raw, chain []string) (*raw, error) {
	if r, ok := done[name]; ok {
		return r, nil
	}
	for i, seen := range chain {
		if seen == name {
			cycle := append(append([]string{}, chain[i:]...), name)
			return nil, &Error{Source: d.source, Line: d.profiles[name].line, Path: "profiles." + name + ".extends",
				Kind: ErrCycle, Detail: strings.Join(cycle, " -> ")}
		}
	}
	own := d.profiles[name]
	if own.extends == nil {
		done[name] = clone(own)
		return done[name], nil
	}
	parent := *own.extends
	if _, ok := d.profiles[parent]; !ok {
		return nil, &Error{Source: d.source, Line: own.line, Path: "profiles." + name + ".extends",
			Kind: ErrNotFound, Detail: fmt.Sprintf("parent %q is not defined", parent)}
	}
	base, err := d.merge(parent, done, append(chain, name))
	if err != nil {
		return nil, err
	}
	r := clone(base)
	r.line, r.extends = own.line, own.extends
	r.tools = overlay(r.tools, own.tools)
	r.agents = overlay(r.agents, own.agents)
	pick(&r.os, own.os)
	pick(&r.sync, own.sync)
	pick(&r.revision, own.revision)
	pick(&r.transport, own.transport)
	pick(&r.server, own.server)
	pick(&r.desktop, own.desktop)
	pick(&r.peers, own.peers)
	pick(&r.scope, own.scope)
	pick(&r.cpa, own.cpa)
	pick(&r.autoRecover, own.autoRecover)
	pick(&r.replace, own.replace)
	done[name] = r
	return r, nil
}

func (d *document) finish(name string, r *raw) (Profile, error) {
	p := Profile{
		Name:          name,
		OS:            str(r.os),
		Tools:         overlay(map[string]string{}, r.tools),
		Agents:        overlay(map[string]string{}, r.agents),
		AgentHomeSync: flag(r.sync),
		Revision:      str(r.revision),
		Transport:     str(r.transport),
		Server:        str(r.server),
		Desktop:       str(r.desktop),
		Peers:         str(r.peers),
		Scope:         str(r.scope),
		CPA:           str(r.cpa),
		AutoRecover:   flag(r.autoRecover),
		Replace:       flag(r.replace),
	}
	path := "profiles." + name + ".t3"
	switch {
	case (p.Peers == "") != (p.Scope == ""):
		return Profile{}, &Error{Source: d.source, Line: r.line, Path: path + ".mesh", Kind: ErrMissing,
			Detail: "peers and scope must be declared together after inheritance"}
	case p.Peers != "" && p.Server == "":
		return Profile{}, &Error{Source: d.source, Line: r.line, Path: path + ".server", Kind: ErrMissing,
			Detail: "a mesh requires the T3 server to be declared"}
	case p.Desktop != "" && p.Server == "":
		return Profile{}, &Error{Source: d.source, Line: r.line, Path: path + ".server", Kind: ErrMissing,
			Detail: "the Desktop requires the T3 server to be declared"}
	}
	p.Digest = digest(p)
	return p, nil
}

func clone(r *raw) *raw {
	c := *r
	c.tools = maps.Clone(r.tools)
	c.agents = maps.Clone(r.agents)
	return &c
}

func overlay(dst, src map[string]string) map[string]string {
	if src == nil {
		return dst
	}
	if dst == nil {
		dst = make(map[string]string, len(src))
	}
	maps.Copy(dst, src)
	return dst
}

func pick[T any](dst **T, src *T) {
	if src != nil {
		*dst = src
	}
}

func str(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func flag(b *bool) bool { return b != nil && *b }
