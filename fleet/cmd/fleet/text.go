package main

import (
	"fmt"
	"io"
	"maps"
	"slices"
	"strings"

	"fleet/executor"
	"fleet/internal/fleet"
)

var messages = map[string]string{
	"identity_incomplete":       "Falta identificar o ambiente desta geração. Conserva a prova até confirmares a identidade.",
	"release_before_retirement": "O fornecedor indica uma libertação anterior ao pedido de remoção. Confirma a hora com o fornecedor.",

	"unknown_pool":          "Pool desconhecido.",
	"invalid_machine_pools": "Verifica os grupos, as rotas e as permissões da configuração de machine pools.",
	"pool_state":            "Não foi possível confirmar a rotação do pool.",
	"unknown_member":        "A máquina indicada não pertence ao grupo.",
	"desktop_required":      "Esta tarefa exige o grupo da máquina de ambiente gráfico.",
	"missing_pool":          "Indica um pool para usar a preferência de máquina.",
	"empty_pool":            "O pool está vazio.",
	"heavy_missing":         "Falta o executor heavy no destino.",
	"missing_role":          "Falta o papel da máquina no inventário.",
	"invalid_policy":        "Verifica a política privada e as permissões do ficheiro.",
	"busy":                  "Há uma operação em curso.",
	"uncertain":             "Confirma o estado da operação antes de qualquer novo pedido.",
	"request_conflict":      "O pedido, o nome ou a geração entram em conflito com o estado guardado.",
	"coordinator_failure":   "Falhou a leitura ou atualização do estado privado do Fleet.",
	"not_found":             "Máquina ou operação desconhecida.",
	"invalid_arguments":     "Argumentos inválidos.",
	"invalid_inventory":     "Verifica o inventário e o registo local da máquina.",
	"unknown_machine":       "Máquina de execução desconhecida.",
	"unknown_origin":        "Confirma o nome local e o ID do ambiente T3.",
	"unconfirmed":           "Sem confirmação dos recursos ou da identidade.",
	"identity_mismatch":     "O destino não corresponde ao inventário.",
	"stale_observation":     "Observação fora do prazo. Atualiza os dados.",
}

func probeHint(issue executor.ProbeIssue) string {
	switch issue {
	case executor.SSHClient:
		return "Confirma a instalação do cliente SSH na origem."
	case executor.SSHConfirmation:
		return "O Tailscale SSH pediu confirmação adicional. Confirma o acesso no cliente oficial."
	case executor.SSHAccess:
		return "O SSH indicou acesso recusado. Confirma a autorização desta origem."
	case executor.SSHHostKey:
		return "Confirma a identidade do servidor SSH por um canal independente."
	case executor.SSHTimeout:
		return "Expirou a leitura por SSH sem resposta."
	case executor.SSHTransport:
		return "O SSH terminou sem resposta."
	case executor.SSHPartial:
		return "A ligação terminou com uma resposta incompleta. Confirma o serviço no destino."
	case executor.WorkerExit:
		return "A consulta remota terminou com erro. Confirma a entrada SSH e o Fleet no destino."
	case executor.WorkerReply:
		return "A resposta da sonda é inválida. Confirma a versão do Fleet no destino."
	}
	return ""
}

func describe(reasons []fleet.Reason) string {
	var parts []string
	for _, r := range reasons {
		msg := messages[r.Code]
		if msg == "" {
			msg = r.Code
		}
		if r.Machine != "" {
			msg = r.Machine + " · " + msg
		}
		parts = append(parts, msg)
	}
	return strings.Join(parts, ", ")
}

func render(w io.Writer, r result) {
	if r.Source == "snapshot" {
		fmt.Fprintln(w, "Simulação com dados locais")
	}
	switch v := r.Data.(type) {
	case string:
		fmt.Fprintln(w, v)
	case fleet.Inventory:
		fmt.Fprintln(w, "Máquinas de execução")
		for _, name := range slices.Sorted(maps.Keys(v.Machines)) {
			m := v.Machines[name]
			if name == v.Local {
				name += " (local)"
			}
			fmt.Fprintf(w, "%s · %s · %s\n%s\n", name, m.Host, m.System, m.Use)
		}
		fmt.Fprintln(w, "\nDispositivos físicos de teste")
		for _, name := range slices.Sorted(maps.Keys(v.Devices)) {
			d := v.Devices[name]
			client := ""
			if d.Client {
				client = " · cliente T3 Code"
			}
			fmt.Fprintf(w, "%s · %s · %s · %s%s\n%s\n", name, d.Model, d.Type, d.System, client, d.Test)
		}
	case inspection:
		fmt.Fprintf(w, "%s · %s · %s · identidade T3 confirmada · há %d s\n", v.Machine, v.Host, v.Spec.System, v.Age)
		fmt.Fprintf(w, "RAM livre %.1f/%.1f GiB · disco livre %.1f GiB · carga %.2f em %d CPU · tarefas %d/%d\n", v.Available, v.RAM, v.Disk, v.Load, v.Cores, v.Jobs, v.Spec.Limits.Jobs)
		if len(v.Blockers) > 0 {
			fmt.Fprintln(w, "Bloqueios ·", strings.Join(v.Blockers, ", "))
		} else {
			fmt.Fprintln(w, "Sem bloqueios de recursos")
		}
	case route:
		if v.Target == nil {
			destination := v.Preferred
			if v.Pool != "" {
				destination = v.Pool
			}
			fmt.Fprintln(w, "Aguardar ·", destination)
		} else {
			fmt.Fprintln(w, v.Action, "·", *v.Target)
		}
		if len(r.Reasons) > 0 {
			fmt.Fprintln(w, describe(r.Reasons))
		}
	}
}
