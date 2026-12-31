package executor

import (
	"errors"
	"os"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"syscall"
)

var meminfo = regexp.MustCompile(`(?m)^(Mem\w+):\s+(\d+)`)

func systemResources(home string, heavy bool) (Resources, error) {
	var r Resources
	raw, err := os.ReadFile("/proc/meminfo")
	if err != nil {
		return r, err
	}
	info := map[string]uint64{}
	for _, m := range meminfo.FindAllStringSubmatch(string(raw), -1) {
		n, _ := strconv.ParseUint(m[2], 10, 64)
		info[m[1]] = n * 1024
	}
	total, ok1 := info["MemTotal"]
	free, ok2 := info["MemAvailable"]
	if !ok1 || !ok2 {
		return r, errors.New("/proc/meminfo incompleto")
	}
	r.TotalRAM, r.FreeRAM = total, free
	load, err := os.ReadFile("/proc/loadavg")
	if err != nil {
		return r, err
	}
	fields := strings.Fields(string(load))
	if len(fields) == 0 {
		return r, errors.New("carga indisponível")
	}
	if r.Load, err = strconv.ParseFloat(fields[0], 64); err != nil {
		return r, err
	}
	var fs syscall.Statfs_t
	if err := syscall.Statfs(home, &fs); err != nil {
		return r, err
	}
	r.FreeDisk = fs.Bavail * uint64(fs.Frsize)
	r.Cores = runtime.NumCPU()
	if heavy {
		rows, err := runningHeavyScopes()
		if err != nil {
			return r, err
		}
		group, _ := os.ReadFile("/proc/self/cgroup")
		r.recordScopes(rows, string(group))
	}
	return r, err
}
