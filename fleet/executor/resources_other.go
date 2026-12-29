//go:build !darwin && !linux

package executor

import "errors"

func systemResources(string, bool) (Resources, error) {
	return Resources{}, errors.New("medição de recursos não suportada neste sistema")
}
