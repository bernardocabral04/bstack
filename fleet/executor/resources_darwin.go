package executor

import (
	"errors"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"syscall"
)

var (
	pageSize = regexp.MustCompile(`page size of (\d+)`)
	pageFree = regexp.MustCompile(`Pages (?:free|inactive|speculative):\s+(\d+)`)
)

func systemResources(home string, heavy bool) (Resources, error) {
	var r Resources
	vm, err := output("vm_stat")
	if err != nil {
		return r, err
	}
	m := pageSize.FindStringSubmatch(vm)
	if m == nil {
		return r, errors.New("vm_stat sem tamanho de página")
	}
	page, _ := strconv.ParseUint(m[1], 10, 64)
	for _, p := range pageFree.FindAllStringSubmatch(vm, -1) {
		n, _ := strconv.ParseUint(p[1], 10, 64)
		r.FreeRAM += n * page
	}
	total, err := output("sysctl", "-n", "hw.memsize")
	if err != nil {
		return r, err
	}
	if r.TotalRAM, err = strconv.ParseUint(total, 10, 64); err != nil {
		return r, err
	}
	load, err := output("sysctl", "-n", "vm.loadavg")
	if err != nil {
		return r, err
	}
	fields := strings.Fields(strings.Trim(load, "{} "))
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
	r.FreeDisk = fs.Bavail * uint64(fs.Bsize)
	r.Cores = runtime.NumCPU()
	if heavy {
		r.Scopes, err = heavyScopes()
	}
	return r, err
}
