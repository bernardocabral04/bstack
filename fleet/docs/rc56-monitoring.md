# Monitorização para agentes · RC56

[Início](../README.md) · [Operação](operations.md) · [Reserva](warm.md) · Provas

`fleet monitor --json` lê a CLI uma vez, compara com a leitura anterior e termina. Diz o que mudou, o que continua por confirmar e que consulta fazer a seguir. Não envia avisos, não inicia serviços e não altera recursos do Fleet.

```sh
fleet monitor --json                 # leitura normal
fleet monitor --json --mesh          # inclui as revogações CPA
fleet monitor --json --pool boxes    # inclui as máquinas de um grupo, por SSH
fleet monitor --json --no-state      # sem comparar nem escrever
fleet monitor                        # texto para uma pessoa
```

## Decidir pela saída

| Código | `status` | O que fazer |
| --- | --- | --- |
| 0 | `ok` | Nada. Pode haver alertas `info` |
| 3 | `alert` | Tratar os alertas com `notify: true` |
| 3 | `error`, `busy` | Outra leitura usa o mesmo estado. Repetir |
| 5 | `incomplete` | Uma fonte falhou. Os alertas mostrados são válidos, mas a ausência de outros não prova nada |
| 4 | `error` | O estado da monitorização não se lê ou não se guardou. Usar `--no-state` para continuar a ver |
| 2 | `error` | Argumentos inválidos |

Um agente só precisa de `data.alerts` e `data.resolved`, filtrados por `notify`. Uma situação que se mantém tem o mesmo `id` e `notify: false`.

**A novidade é entregue uma vez por ficheiro de estado.** Dois consumidores independentes precisam de `--state` diferentes. Se o consumidor falhar depois da leitura, o alerta continua em `alerts` enquanto estiver aberto, mas o seu fecho não se repete.

## Contrato `fleet.monitor/v1`

O envelope é o da CLI, com `version: 1` e `command: "monitor"`. O esquema de `data` está em `data.schema`. Novos campos podem aparecer na mesma versão. Uma alteração de significado exige outra. Exemplo de um alerta:

```json
{
  "id": "9b1f0c7a52e6d384",
  "code": "operation_uncertain", "category": "work", "severity": "critical",
  "state": "active", "change": "opened", "notify": true, "announced": true,
  "message": "O efeito da operação não está confirmado.",
  "subject": {"kind": "operation", "id": "r1", "name": "lab", "generation": 1},
  "evidence": {"reason": "lost_reply", "operationId": "r1", "stage": "create", "proofAt": "2026-12-24T19:44:20Z"},
  "action": {"argv": ["fleet", "operation", "get", "r1", "--json"], "effect": "local_read",
             "avoid": "Não repitas o pedido nem uses outro ID. Pode já ter produzido efeitos."},
  "source": "operations", "firstSeenAt": "…", "lastConfirmedAt": "…", "changedAt": "…", "occurrences": 1
}
```

- `change` é `opened`, `reopened`, `escalated`, `deescalated`, `unchanged`, `resolved` ou `untracked` (com `--no-state`).
- `state` é `active`, `unverified` ou `resolved`. `unverifiedReason` e `resolution` explicam os dois últimos.
- `proofAt` é a data da última prova. `lastConfirmedAt` é a última vez que o monitor viu a situação.
- `action.argv` é uma consulta. `local_read` lê o estado da CLI, `remote_read` pode contactar outra máquina e `receipt_refresh` pergunta ao executor pelo mesmo trabalho e guarda a resposta. Nenhuma reenvia, cancela, liberta ou inicia. Com política replicada, uma leitura local também consulta a testemunha.

### O que cada parte distingue

| Campo | Significado |
| --- | --- |
| `cost.providers[].costCents` | Custo unitário declarado na política. `null` com `state: "unknown"` quando não existe |
| `cost.reservedCents` | Valor retido pelas máquinas registadas. `reservedBasis: "lower_bound"` indica que há máquinas sem custo conhecido ou que o orçamento não foi lido |
| `cost.actualSpend` | Sempre `unknown`. O Fleet não lê faturação |
| `quota` | Sempre `unknown`. A CLI não lê a quota do fornecedor. `capacity.providers[].limit` é um limite da política |
| `work` | Contagens. `null` significa que a fonte não foi lida, nunca zero |
| `coordinator` | `active`, `inactive` ou `unknown` |
| `sources` | Resultado de cada leitura, com a última que correu bem e as falhas seguidas |

### Códigos

| Categoria | Códigos | Gravidade |
| --- | --- | --- |
| Custo | `cost_unknown`, `budget_exceeded` | `info` sem máquinas, senão aviso. Crítico quando a reserva ultrapassa o orçamento |
| Quota | `quota_unknown` | `info` |
| Capacidade | `provider_full`, `warm_below_target`, `pool_full` | Aviso. Crítico com a reserva a zero, `info` se a reposição já arrancou |
| Fila | `queue_stalled`, `transport_stalled`, `operation_blocked` | Aviso. Crítico se não houver coordenador |
| Prova antiga | `machine_proof_stale`, `job_proof_stale`, `link_proof_missing`, `pool_proof_stale` | Aviso |
| Indisponibilidade | `coordinator_inactive`, `machine_unavailable`, `pool_member_unavailable` | Conforme o trabalho pendente ou a identidade |
| Trabalho incerto | `operation_uncertain`, `job_uncertain`, `transport_uncertain`, `operation_overdue` | Crítico. Aviso no último |
| Libertação | `release_pending` | Aviso. Crítico se a resposta ao fecho se perdeu |
| Revogação | `link_revocation_pending`, `transport_revocation_pending`, `cpa_revocation_pending` | Crítico. Aviso quando a fila já aceitou o cancelamento |
| Recolha | `source_unavailable`, `collector_failed`, `evidence_lost` | Aviso ou crítico |

Um fecho com resposta perdida gera só `release_pending`. Quando nenhuma fonte responde há um único `collector_failed`.

## Quando um alerta fecha

Só fecha quando a sua fonte foi lida nesta passagem e já não mostra a situação. Uma falha, uma fonte não pedida ou um registo desaparecido deixam-no `unverified`. Uma operação só fecha com `operation get`. Se a base ou a fila perder registos, aparece `evidence_lost`. Após uma reposição deliberada, retira o ficheiro de estado da monitorização para recomeçar a comparação.

Uma resposta com data fora de um minuto, versão desconhecida ou campos em falta conta como falha. A espera por comando é de 30 segundos. Uma máquina ou um trabalho sem prova durante 10 minutos fica fora do prazo e uma fila sem progresso conta como parada ao fim de 10 minutos, ou 90 segundos sem coordenador. Os limites mudam com `--timeout-seconds`, `--stale-seconds` e `--queue-seconds`.

## Privacidade e estado

A saída não tem campos de texto livre vindos da CLI. Contém códigos, contagens, datas, IDs de pedidos e nomes de máquinas. Endereços, identificadores externos, perfis, argumentos e conteúdos ficam de fora. Um motivo que não seja um código passa a `unrecognised` e o `stderr` é descartado. **Um ID de pedido escolhido por ti aparece nos alertas**, por isso não lhe ponhas informação privada.

O processo filho recebe só o ambiente necessário. `CPA_POOL_KEY` nunca lhe chega. O estado fica em `~/.local/state/fleet/monitor/live.json` (0600, pasta 0700), ou em `simulation.json` com `--simulate`. Um ficheiro ilegível nunca é substituído.

A única escrita fora desse ficheiro vem da própria CLI. Se a pasta de transporte já existir, `transport list` cria nela `ops/` e `transport.lock` quando faltam.

## Integração

O pacote [`fleet/monitoring`](../monitoring/monitor.go) só usa a biblioteca padrão e `internal/jsoncheck`. A ligação à CLI é uma chamada:

```go
if len(args) > 0 && args[0] == "monitor" {
	return monitoring.Run(args[1:], out, errOut)
}
```

Sem `--fleet`, o comando consulta o próprio executável. Assim o monitor e a CLI têm sempre a mesma versão. O empacotamento encontra os ficheiros através de `go list`. Para usar com uma versão da CLI sem este comando, compila [`monitoring/cmd/fleet-monitor`](../monitoring/cmd/fleet-monitor/main.go) e indica `--fleet /caminho/fleet`.

Fontes consultadas: `status`, `operation get` por cada operação pendente (até 64), `doctor cloud`, `daemon status`, `warm status`, `transport list` e, a pedido, `mesh ready` e `pool status`.

## Limites

- **Quota e despesa real** não têm fonte na CLI. Ficam desconhecidas até um adaptador as declarar.
- **Revogações CPA** só aparecem com `--mesh`, que pode contactar os adaptadores. Para as ver sem contacto, `fleet status` teria de expor os cortes pendentes de `cpa-revocation.json`.
- **Gestor remoto ou réplica.** Num cliente que só encaminha para um gestor, quase todas as leituras são recusadas e o resultado é `incomplete`. Corre o monitor na máquina do gestor. Com réplica, `doctor cloud` não se aplica e o orçamento fica `unavailable`. O estado da própria réplica não é avaliado.
- **Disponibilidade do fornecedor.** `doctor cloud` descreve a política local. Não prova acesso à conta nem ao serviço.
- **Trabalho terminado com falha** não gera alerta. Consulta o resultado do pedido.
- Não há execução periódica nem envio. Quem chama decide o intervalo e o canal.
