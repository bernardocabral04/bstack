//go:build !unix

package legacy

func fakeMode(string) int { return 3 }
