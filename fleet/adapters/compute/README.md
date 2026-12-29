# Adaptador de computação · `fleet-compute`

[Início](../../README.md) · [Operação](../../docs/compute.md) · [Adaptador de máquinas](../host/README.md)

**Testado em macOS e com um executor Linux na RC40 e na RC90.** O adaptador corre um argv autorizado numa máquina local ou acessível por SSH com chave fixada. A execução continua se o cliente cair. Cada pedido é identificado pelo `requestId` e reconciliado por esse ID, sem repetição incerta. A confiança vem só da [política privada](#política-privada). O pedido nunca acrescenta destinos, chaves, variáveis de ambiente ou uma shell.

Um [projeto Git aprovado](../../docs/workloads.md#projetos-aprovados) corre numa pasta exclusiva do pedido e devolve alterações e artefactos verificados.

A CLI fixa os resumos de `fleet-compute`, `fleet_compute.py` e `agent.py`, por esta ordem. Em execução não é lido mais nenhum ficheiro. `tests/fake_agent.py` só serve para os testes.

## Protocolo

A CLI envia uma linha JSON por stdin. O stdout recebe sempre uma linha JSON. O stderr fica vazio. Requer Python 3.9 ou posterior no controlador e Python 3.7 ou posterior num destino Linux. Num destino macOS requer Python 3.13, a primeira versão com `os.waitid`. Os projetos precisam também de Git 2.32 no controlador.

```json
{"version": 1, "action": "submit", "requestId": "build-184", "name": "worker-03", "generation": 2,
 "environmentId": "env-worker-03", "externalId": "h1-…", "bootId": "b1-…",
 "argv": ["/usr/bin/make", "-C", "/home/operator/fleet-work/repo", "test"]}
```

```json
{"version": 1, "requestId": "build-184", "name": "worker-03", "generation": 2,
 "environmentId": "env-worker-03", "externalId": "h1-…", "bootId": "b1-…",
 "status": "running", "reason": "running"}
```

- `action` é `submit`, `status`, `logs`, `collect` ou `discard`. Só o `submit` aceita `argv`, com 1 a 256 elementos, sem NUL e até 64 KiB no total. Todos os outros campos são obrigatórios. Chaves desconhecidas são recusadas.
- A resposta repete os seis campos do pedido. O `bootId` e o `externalId` são os observados no destino quando o agente respondeu. Seguem-se `status` e `reason`, `exitCode` quando há código de saída, e `logs` apenas na ação `logs`. As ações `collect` e `discard` acrescentam `result`.
- `status` é `running`, `succeeded`, `failed`, `uncertain` ou `blocked`. Um trabalho `running` ou `uncertain` continua a ocupar a vaga, no Fleet e no destino.

| Saída | Quando |
| --- | --- |
| 0 | `running`, `succeeded` ou um fim comprovado do trabalho (`exit_nonzero`, `signaled`, `time_limit`, `spawn_failed`, `operator_resolved` e as [razões do resultado](#razões)) |
| 2 | `failed/invalid_request`. Nada foi executado |
| 3 | `blocked`. Falta configuração, identidade, capacidade ou autorização |
| 4 | `failed` do adaptador antes de qualquer efeito, por exemplo `unreachable` num `submit` |
| 5 | `uncertain`. Reconciliar com `status` pelo mesmo `requestId` |

## Ações

| Ação | Efeito | Resposta |
| --- | --- | --- |
| `submit` | Verifica a identidade e a admissão no destino. Se o ID for novo, regista-o e inicia o supervisor. Se já existir com os mesmos argumentos, não executa nada | Estado atual do trabalho. Com outros argumentos, `blocked/request_conflict` |
| `status` | Nenhum | Estado registado no destino. Um ID desconhecido devolve `uncertain/not_found` |
| `logs` | Nenhum | Estado e, no máximo, os últimos `logReplyBytes` da saída, em UTF-8 |
| `collect` | Grava o resultado confirmado de um projeto em `resultsDir`, no controlador | Estado e `result` com o caminho e os resumos. Repetir devolve o mesmo |
| `discard` | Apaga a cópia do destino, só depois de confirmar a cópia local | Estado e `result.status: "discarded"`. Repetir devolve o mesmo |

**Reconciliação.** Um `submit` com `uncertain` nunca é repetido pelo adaptador. A CLI chama `status` com o mesmo ID. Com árbitro, `not_found` mantém o pedido pendente. Não reenviar uma operação consumida. O destino serializa os pedidos e executa cada ID uma só vez, mesmo se o envio anterior chegar depois. Nunca usar um ID novo para o mesmo trabalho.

**Independência do cliente.** O agente inicia o supervisor com `setsid` e duplo fork, sem herdar o stdin, o stdout ou o stderr da sessão. O supervisor ignora SIGHUP. Corre o argv com `execvpe`, sem shell, num grupo de processos próprio, e regista o fim. O corte do SSH, do controlador ou da sessão inteira não o interrompe. Os [testes](tests/test_fleet_compute.py) matam o grupo do agente a meio da resposta.

**Fim do trabalho.** O trabalho termina quando o processo do argv sai. Os processos que deixou no mesmo grupo recebem SIGTERM e, 2 s depois, SIGKILL. Ao atingir `maxSeconds`, o grupo recebe SIGTERM e, 5 s depois, SIGKILL. O resultado é `failed/time_limit`.

**Ambiente do trabalho.** A pasta de trabalho é `workdir`. O ambiente contém apenas `PATH`, `HOME`, `LANG`, `USER`, `LOGNAME` e `FLEET_COMPUTE_REQUEST_ID`, `FLEET_COMPUTE_NAME` e `FLEET_COMPUTE_GENERATION`. O stdin é `/dev/null` e o umask é 077. Não chega nenhuma variável, chave ou agente SSH do controlador.

## Identidade

| `identity` | `externalId` | `bootId` | Comprovado no destino |
| --- | --- | --- | --- |
| `host` (omissão) | `h1-` + resumo do ID da máquina, como no `fleet-host` | `b1-` + resumo da máquina e do arranque | ID da máquina, `hostname` e arranque |
| `anthropic` | `ant-` + SHA-256 de `CLAUDE_CODE_REMOTE_SESSION_ID`, como no adaptador Anthropic | `boot_id` do Linux, tal como está | Sessão nos processos do mesmo utilizador com `CLAUDE_CODE_REMOTE=true`, ID T3 e arranque |
| `openai` | UUID da tarefa Codex, fixado na política | SHA-256 dos bytes de `boot_id`, como no adaptador OpenAI | ID T3 e arranque. O UUID da tarefa não é visível na VM |

Em todos os tipos, o destino lê o ID da máquina. Sem ele, devolve `blocked/identity_unavailable`. `hostId` fixa o resumo `h1-` também nos alvos cloud. `hostname` é obrigatório em `host` e opcional nos outros. Por SSH, a chave do anfitrião fixada é obrigatória em todos os tipos.

**T3.** Com `t3Base`, o destino lê `t3Base/userdata/environment-id` e exige que seja igual a `environmentId`. O ficheiro tem de ser regular, pertencer ao utilizador e não passar por uma ligação simbólica. Em `anthropic`, por omissão, usa `~/.local/share/fleet/NOME-gGERAÇÃO/t3`, a pasta do adaptador Anthropic. Em `openai`, `t3Base` e `externalId` são obrigatórios, porque a pasta inclui o nonce da preparação.

**Sessão Anthropic.** Uma sessão SSH não herda as variáveis do Claude Code. O agente lê `/proc/PID/environ` dos processos do mesmo UID e guarda só o resumo da sessão. Zero sessões dão `provider_identity_unavailable`. Duas ou mais dão `provider_identity_ambiguous`. O conteúdo desses ambientes não sai da função nem do destino.

## Política privada

Por omissão em `~/.config/fleet/compute.json`, ou no caminho de `FLEET_COMPUTE_CONFIG`. O ficheiro tem de pertencer ao utilizador, com modo 600, sem ligação simbólica e numa pasta sem escrita para outros. Ver o [exemplo fictício](compute.example.json).

| Campo | Uso |
| --- | --- |
| `provider`, `target` | `local` com `target: "local"`, ou `ssh` com `utilizador@anfitrião` |
| `hostKey`, `sshPort`, `identityFile` | Chave pública do anfitrião, obrigatória em SSH e obtida por um canal independente. A chave pessoal fica no disco do operador |
| `identity`, `hostname`, `hostId`, `externalId`, `t3Base` | Ver [Identidade](#identidade). `externalId` é opcional em `host` e `anthropic` |
| `environmentId` | Obrigatório. O pedido tem de o repetir |
| `workdir` | Pasta absoluta e normalizada no destino. Tem de existir, ser do utilizador, sem escrita para grupo ou outros e sem ligações simbólicas no caminho. O adaptador não a cria |
| `slots` | Trabalhos simultâneos neste destino, de 1 a 64 |
| `maxSeconds`, `logBytes`, `logReplyBytes`, `keepLogs`, `maxJobs` | Limites. Por omissão 3600 s, 1 MiB por trabalho, 64 KiB por resposta, 100 logs guardados, 10 000 registos |
| `projects` | Projetos aprovados e os seus comandos. Ver o [guia](../../docs/workloads.md#projetos-aprovados). Com esta secção, `commands` pode faltar em `allowlist` |
| `resultsDir` | Pasta privada do controlador para os resultados. Por omissão `~/.local/state/fleet/compute-results` |
| `sourceBytes`, `resultBytes`, `keepResults` | Limites dos projetos: 8 MiB de código, 8 MiB de resultado e 20 pedidos por descartar. Os dois primeiros vão até 32 MiB |
| `argv`, `commands` | `receipt-only` aceita apenas `status` com recibo, exige `externalId` e `t3Base` e recusa `commands`. Ver [recuperação](../../docs/compute.md#recibos-após-promoção). `allowlist` exige que o argv seja igual a uma entrada de `commands`. `operator` aceita qualquer argv explícito, exceto shells, `env`, `sudo`, `su`, `doas`, `ssh`, `nohup`, `setsid` e `xargs` como programa |

O modo `operator` não é uma sandbox. Um interpretador como `python3 -c` continua a correr código arbitrário. Usa-o só quando o próprio operador escreve o argv.

O SSH ignora `~/.ssh/config` e os `known_hosts` do utilizador. Cada chamada cria um `known_hosts` temporário só com a chave fixada. Usa `StrictHostKeyChecking=yes`, `BatchMode`, sem reencaminhamentos, sem atualização de chaves e sem multiplexação. Do ambiente local passam só `PATH`, `HOME`, `USER`, `LOGNAME` e `SSH_AUTH_SOCK`. O agente SSH local autentica a ligação, mas com `ForwardAgent=no` não chega ao destino.

## Estado no destino

Em `~/.local/state/fleet/compute`, com pastas 0700 e ficheiros 0600. As pastas `.local` e `state` não podem ter escrita para grupo ou outros. Nenhuma pasta do caminho pode ser uma ligação simbólica. Todas as alterações usam um bloqueio exclusivo.

- `jobs/RESUMO/job.json` guarda o registo do ID. Os registos nunca são apagados pelo adaptador. Em `maxJobs`, `submit` devolve `blocked/state_full`.
- `jobs/RESUMO/log` e `log.1` rodam em metades. O total por trabalho nunca passa de `logBytes` e guarda sempre o fim. Só os `keepLogs` trabalhos terminados mais recentes conservam os logs. Nos restantes, `logs` devolve `logs_expired`.
- `work/RESUMO` é a pasta de um projeto em curso. É apagada antes de libertar a vaga. O que não sair é apagado na admissão seguinte de um projeto.
- `results/RESUMO` guarda o resultado selado até ao `discard`. Em `keepResults`, um novo projeto recebe `blocked/results_full`.
- `active.json` conta as vagas. `fence.json` guarda a maior geração admitida por nome.

## Admissão

Por ordem, o `submit` exige:

1. A identidade da política e do pedido. O controlador recusa antes de contactar o destino se o `environmentId`, o `externalId` fixado ou o formato do tipo diferirem.
2. O argv autorizado.
3. A identidade observada no destino.
4. O mesmo arranque do pedido, com `boot_mismatch` em caso contrário.
5. Uma geração não inferior à admitida, com `stale_generation` em caso contrário.
6. A pasta de trabalho segura.
7. Uma vaga livre, com `no_capacity` em caso contrário.

`status` e `logs` com outra geração dão `generation_mismatch`.

## Estados por resolver

| Razão `uncertain` | Significado |
| --- | --- |
| `interrupted` | O arranque mudou antes de o fim ser registado. O processo já não existe, mas o efeito pode ter ocorrido |
| `supervisor_lost` | O supervisor desapareceu sem registar o fim |
| `start_unconfirmed` | O agente desapareceu antes de o supervisor arrancar |
| `not_found` | O destino não tem registo deste ID |
| `timeout`, `transport_lost`, `agent_unconfirmed`, `unreachable` numa consulta | A resposta não chegou. O trabalho pode estar em qualquer estado |

Estes estados mantêm a vaga ocupada. Depois de verificar os efeitos, o operador fecha o trabalho com o comando abaixo. O comando exige `externalId` fixado na política e recusa com `job_alive` se o processo do trabalho ainda existir no mesmo arranque.

```sh
adapters/compute/fleet-compute resolve NOME REQUEST_ID GERAÇÃO
```

## Razões

| Grupo | Razões |
| --- | --- |
| Pedido e política | `invalid_request`, `not_configured`, `config_insecure`, `config_invalid`, `environment_mismatch`, `identity_mismatch`, `identity_kind_mismatch`, `identity_unconfirmed`, `receipt_only`, `argv_not_allowed` |
| Projeto, no controlador | `project_not_allowed`, `project_command_not_allowed`, `project_digest_mismatch`, `project_unavailable`, `project_unsupported`, `project_sensitive`, `project_too_large` |
| Projeto, no destino | `source_mismatch`, `workspace_unavailable`, `results_full` |
| Resultado que falha o trabalho | `artifact_missing`, `result_too_large`, `result_unsupported`, `result_sensitive`, `result_unreadable`, `result_error` |
| Recolha | `result_unconfirmed`, `result_not_collected`, `result_mismatch`, `discard_incomplete`, `local_result_conflict`, `local_result_unwritable`, `results_dir_unsafe`. Em `result.reason`: `no_result`, `not_project`, `result_lost`, `result_discarded` |
| Transporte | `host_key_mismatch`, `ssh_auth_failed`, `unreachable`, `timeout`, `transport_unavailable`, `transport_lost`, `python_missing`, `agent_unconfirmed`, `internal_error` |
| Identidade no destino | `identity_unavailable`, `hostname_mismatch`, `host_mismatch`, `identity_mismatch`, `provider_identity_unavailable`, `provider_identity_ambiguous`, `t3_identity_missing`, `t3_identity_unsafe`, `environment_mismatch` |
| Admissão | `boot_mismatch`, `stale_generation`, `generation_mismatch`, `request_conflict`, `workdir_missing`, `workdir_unsafe`, `no_capacity`, `state_full`, `state_unsafe` |
| Trabalho | `starting`, `running`, `exited`, `exit_nonzero`, `signaled`, `time_limit`, `spawn_failed`, `operator_resolved`, `interrupted`, `supervisor_lost`, `start_unconfirmed`, `not_found`, `logs_expired`, `agent_error` |

## Limites

- Na RC90 um projeto correu por SSH na Linux Box 2 com um lançador de laboratório para admissão e HOME privado. A prova de uma VM cloud requer uma verificação separada. A identificação da sessão Anthropic por `/proc` só tem testes unitários com dados fictícios.
- `openai` não comprova a tarefa Codex no destino. A ligação depende da chave do anfitrião, do ID T3, do arranque e, se fixado, de `hostId`.
- A sessão Anthropic é uma declaração de processos do mesmo UID. Um trabalho pode criar um processo com outra sessão. Nesse caso o destino fica `provider_identity_ambiguous` e recusa, sem aceitar uma identidade falsa. A Anthropic não fornece atestação.
- A ocupação conta só os trabalhos deste adaptador. Outra carga na máquina não é considerada.
- O supervisor não sobrevive a um reinício. Os trabalhos interrompidos ficam `uncertain/interrupted` até o operador os resolver.

## Testes

Os testes não abrem SSH nem usam a rede. O agente corre num HOME temporário com uma identidade fictícia, e os trabalhos são processos Python locais.

```sh
cd adapters/compute
python3 -B -m unittest discover -s tests -v
```
