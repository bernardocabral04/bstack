package main

import (
	"io"
	"regexp"
	"slices"
)

const cloudMachinesUsage = `fleet cloud create NOME PERFIL | setup NOME [PERFIL] | wake NOME | off NOME | list | mesh | keep | gate | publish | deploy [--manifest-sha256 HEX]
  Usa sessões alojadas do Claude Code como máquinas do T3 Code, com os contextos, as skills e os pools de um perfil do Agent Home.
  A configuração fica em ~/.config/fleet/cloud.json. keep acorda as máquinas e destina-se a um agendamento por minuto.
  gate abre o T3 desta máquina às da cloud e corre até ser parado. publish envia o programa das máquinas para o repositório privado.
  deploy instala o controlador na máquina indicada em controller. Os outros comandos passam a correr lá.
  Código 0: feito. 2: recusado ou incompleto.`

var cloudMachineName = regexp.MustCompile(`^[a-z][a-z0-9-]{2,30}$`)

func cloudMachinesArgs(args []string) ([]string, string, bool) {
	pin := ""
	if n := len(args); n >= 2 && args[n-2] == "--manifest-sha256" {
		if pin = args[n-1]; !providerManifestPin.MatchString(pin) {
			return nil, "", false
		}
		args = args[:n-2]
	}
	if len(args) == 0 || slices.ContainsFunc(args[1:], func(name string) bool { return !cloudMachineName.MatchString(name) }) {
		return args, pin, false
	}
	names := len(args) - 1
	switch args[0] {
	case "list", "mesh", "keep", "gate", "publish", "deploy":
		return args, pin, names == 0
	case "wake", "off":
		return args, pin, names == 1
	case "create":
		return args, pin, names == 2
	case "setup":
		return args, pin, names == 1 || names == 2
	}
	return args, pin, false
}

func cloudMachines(args []string, out, errOut io.Writer) int {
	return packagedCloud("cloud", cloudMachinesUsage, cloudMachinesArgs, args, out, errOut)
}
