package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"syscall"

	"fleet/internal/jsoncheck"
)

const versionSkill = "plugin/skills/manage/SKILL.md"

var releaseName = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$`)

func versionRequest(args []string) bool {
	for _, arg := range args {
		switch arg {
		case "--json":
			continue
		case "version", "--version":
			return true
		default:
			return false
		}
	}
	return false
}

// The envelope's version is the CLI protocol. The package version belongs in data.
type versionInfo struct {
	Package        string `json:"package"`
	OS             string `json:"os"`
	Arch           string `json:"arch"`
	Version        string `json:"version,omitempty"`
	ManifestSHA256 string `json:"manifestSha256,omitempty"`
	FleetSHA256    string `json:"fleetSha256,omitempty"`
	SkillSHA256    string `json:"skillSha256,omitempty"`
}

func (v versionInfo) String() string {
	if v.Package == "local_match" {
		return "fleet " + v.Version + " · " + v.OS + "/" + v.Arch + " · CLI e skill conferidas com o manifesto local"
	}
	return "fleet · sem pacote · " + v.OS + "/" + v.Arch
}

type versionFile struct {
	SHA256 string `json:"sha256"`
	Size   int64  `json:"size"`
	Exec   *bool  `json:"exec"`
}

// Inspect only fixed package paths. A manifest cannot select a file to read.
func openVersionFile(path string, limit int64) (*os.File, os.FileInfo, bool) {
	return openVersionEntry(path, limit, false)
}

func openVersionEntry(path string, limit int64, allowEmpty bool) (*os.File, os.FileInfo, bool) {
	real, err := filepath.EvalSymlinks(path)
	if err != nil || real != path {
		return nil, nil, false
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, nil, false
	}
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() < 0 || st.Size() > limit ||
		st.Size() == 0 && (!allowEmpty || st.Mode().Perm()&0111 != 0) ||
		st.Sys().(*syscall.Stat_t).Nlink != 1 {
		f.Close()
		return nil, nil, false
	}
	return f, st, true
}

func (entry versionFile) matches(path string, binary bool) bool {
	return entry.checkFile(path, binary, binary)
}

func (entry versionFile) checkFile(path string, executable, running bool) bool {
	// A Python package initializer can legitimately be empty. It is still
	// covered by the same mode, size, link count and digest verification.
	emptyInit := entry.Size == 0 && !executable && !running && filepath.Base(path) == "__init__.py"
	f, st, ok := openVersionEntry(path, 64<<20, emptyInit)
	if !ok {
		return false
	}
	defer f.Close()
	if st.Size() != entry.Size || entry.Exec == nil || *entry.Exec != executable || (st.Mode()&0o100 != 0) != executable {
		return false
	}
	if running && runtime.GOOS == "linux" {
		running, err := os.Stat("/proc/self/exe")
		if err != nil || !os.SameFile(st, running) {
			return false
		}
	}
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, entry.Size+1))
	return err == nil && n == entry.Size && hex.EncodeToString(h.Sum(nil)) == entry.SHA256
}

func queryVersion(r *result) int {
	r.Source = "binary"
	info := versionInfo{Package: "unpackaged", OS: runtime.GOOS, Arch: runtime.GOARCH}
	r.Data = info
	invalid := func(reason string) int {
		info.Package = "invalid"
		r.Data = info
		return r.fail(reason, "", 5)
	}
	self, err := os.Executable()
	if err != nil {
		return invalid("binary_unavailable")
	}
	self, err = filepath.EvalSymlinks(self)
	if err != nil {
		return invalid("binary_unavailable")
	}
	root := filepath.Dir(filepath.Dir(self))
	if self != filepath.Join(root, "bin/fleet") {
		return 0
	}
	path := filepath.Join(root, "manifest.json")
	installed := filepath.Base(filepath.Dir(root)) == "versions"
	if _, err := os.Lstat(path); os.IsNotExist(err) && !installed {
		return 0
	}
	r.Source = "manifest"
	const maxManifest = 1 << 20
	f, st, ok := openVersionFile(path, maxManifest)
	if !ok {
		return invalid("invalid_manifest")
	}
	defer f.Close()
	raw, err := io.ReadAll(io.LimitReader(f, maxManifest+1))
	var manifest struct {
		Format  int                    `json:"format"`
		Version string                 `json:"version"`
		OS      string                 `json:"os"`
		Arch    string                 `json:"arch"`
		Fleet   string                 `json:"fleet"`
		Files   map[string]versionFile `json:"files"`
	}
	if err != nil || int64(len(raw)) != st.Size() || !jsoncheck.Unique(raw) || json.Unmarshal(raw, &manifest) != nil ||
		manifest.Format != 1 || !releaseName.MatchString(manifest.Version) || manifest.Fleet != "native" ||
		manifest.OS != runtime.GOOS || manifest.Arch != runtime.GOARCH ||
		installed && filepath.Base(root) != manifest.Version+"-"+runtime.GOOS+"-"+runtime.GOARCH {
		return invalid("invalid_manifest")
	}
	binary, skill := manifest.Files["bin/fleet"], manifest.Files[versionSkill]
	if !binary.matches(self, true) {
		return invalid("binary_mismatch")
	}
	if !skill.matches(filepath.Join(root, versionSkill), false) {
		return invalid("skill_mismatch")
	}
	info.Package, info.Version = "local_match", manifest.Version
	info.ManifestSHA256 = fmt.Sprintf("%x", sha256.Sum256(raw))
	info.FleetSHA256, info.SkillSHA256 = binary.SHA256, skill.SHA256
	r.Data = info
	return 0
}
