package main

import "fleet/internal/control"

func demoWarm() *control.WarmPolicy {
	return &control.WarmPolicy{
		Profile: "default", Provider: "anthropic",
		MinReady: 5, MaxMachines: 6, MaxAgeSeconds: 7200,
		RetireBeforeSeconds: 900, IdleSeconds: 1800,
	}
}
