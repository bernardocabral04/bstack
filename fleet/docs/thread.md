# Threads T3 completas · `fleet-thread`

[Início](../README.md) · [Acesso entre ambientes](mesh.md) · [Adaptador](../adapters/thread/fleet-thread) · [Computação](../adapters/compute/fleet_compute.py)

**Validado com T3 real e CPA Work no Mac.** O executável `adapters/thread/fleet-thread` corre uma thread T3 completa num ambiente aprovado e acompanha-a até haver prova do fim. Funciona na própria máquina ou numa VM com o mesmo `fleet-thread` instalado, alcançada por SSH com chave fixada. O destino SSH só foi ensaiado em simulação. A interface T3 usada é a CLI documentada e as tabelas SQLite que os testes de recuperação do projeto já leram.

O processo Go trata das reservas, da exclusão e da escolha do ambiente. O adaptador recebe um pedido, prova a máquina e o arranque, aplica a autorização privada do destino, envia o prompt uma única vez e informa o estado. O ficheiro é autónomo: o instalador copia-o sozinho, sem módulos ao lado.

## Contrato

```sh
printf '%s\n' "$pedido" | adapters/thread/fleet-thread
```

O stdin recebe um objeto JSON numa linha. Campos a mais ou em falta, tipos errados ou `generation` booleana devolvem `failed` com `invalid_request`. `argv` só existe em `submit` e contém exatamente uma string, o prompt. O tamanho máximo é 128 KiB.

```json
{"version": 1, "action": "submit", "requestId": "r-0001", "name": "worker-a",
 "generation": 3, "environmentId": "env-a", "externalId": "h1-…",
 "bootId": "b1-…", "argv": ["Resume o registo de erros de ontem"]}
```

O stdout recebe sempre uma linha JSON e o `stderr` fica vazio. Os campos de identidade são devolvidos quando tiverem formato válido. Caso contrário, saem vazios ou com `generation: 0`. `reason` está sempre presente.

```json
{"version": 1, "requestId": "r-0001", "name": "worker-a", "generation": 3,
 "environmentId": "env-a", "externalId": "h1-…", "bootId": "b1-…",
 "status": "succeeded", "reason": "completed", "exitCode": 0, "threadId": "…"}
```

O código de saída segue o `fleet-compute`.

| Saída | Quando |
| --- | --- |
| 0 | `running`, `succeeded` ou `failed` calculado a partir do trabalho |
| 2 | Pedido inválido: `invalid_request`, `unsupported_version`, `invalid_prompt`, `prompt_too_large` |
| 3 | `blocked` |
| 4 | Outro `failed` antecipado, por exemplo `unknown_request`, `request_conflict` ou `unreachable` num `submit` |
| 5 | `uncertain` |

| Ação | Efeito |
| --- | --- |
| `submit` | Valida e envia o prompt. Repetir o mesmo `requestId` com a mesma identidade e o mesmo prompt nunca reenvia nada e devolve o estado atual. Um prompt ou uma identidade diferentes devolvem `failed/request_conflict` |
| `status` | Reconcilia o estado e não tem efeitos no T3 |
| `logs` | Igual a `status`, com `logs`: as mensagens da thread no formato `[papel] texto`, limitadas aos últimos 64 KiB |

`threadId` aparece assim que a thread é observada no T3. `exitCode` aparece nos estados terminais e quando a CLI do T3 devolveu 2.

### Vaga ocupada

| Estado | Foi enviado? | Vaga |
| --- | --- | --- |
| `blocked` | Nunca. Só aparece em `submit`. Falta autorização, identidade, arranque ou pré-condição | Livre |
| `running` | Talvez ou sim. O supervisor, a CLI ou o T3 indicam atividade | Ocupada |
| `uncertain` | Talvez. Falta prova num ou noutro sentido | Ocupada até o operador decidir |
| `succeeded` | Sim, e terminou com prova | Livre |
| `failed` | Não foi enviado, ou a execução falhou com prova | Livre |

`status` e `logs` nunca devolvem `blocked`. Um bloqueio numa consulta passa a `uncertain` com a mesma razão. `succeeded` e `failed` ficam gravados no destino e repetem-se em chamadas seguintes. Os outros estados são recalculados em cada chamada.

### Razões

| Estado | Razões |
| --- | --- |
| `running` | `sending`, `agent_active`, `cli_detached`, `state_unreadable` |
| `succeeded` | `completed` |
| `failed` | `invalid_request`, `unsupported_version`, `invalid_prompt`, `prompt_too_large`, `unknown_request`, `request_conflict`, `launch_failed`, `t3_unavailable`, `run_failed`, `unreachable`, `transport_unavailable` |
| `blocked` | `policy_missing`, `policy_insecure`, `policy_invalid`, `policy_mismatch`, `environments_missing`, `environments_invalid`, `unknown_environment`, `identity_mismatch`, `identity_unavailable`, `provider_identity_unavailable`, `provider_identity_ambiguous`, `boot_mismatch`, `environment_mismatch`, `no_grant`, `grant_expired`, `grant_not_yet_valid`, `grant_ambiguous`, `t3_not_running`, `project_missing`, `project_not_registered`, `provider_disabled`, `t3_state_unreadable`, `remote_chain_refused`, `adapter_digest_mismatch`, `protocol_mismatch`, `host_key_mismatch`, `ssh_auth_failed`, `python_missing` |
| `uncertain` | `launch_unconfirmed`, `submission_unconfirmed`, `thread_unobserved`, `thread_ambiguous`, `provider_mismatch`, `environment_mismatch`, `identity_mismatch`, `state_unreadable`, `boot_changed`, `boot_unconfirmable`, `run_missing`, `run_status_unrecognized`, `result_mismatch`, `awaiting_answer`, `busy`, `state_invalid`, `internal_error`, `timeout`, `transport_lost`, `unreachable`, `transport_unavailable`, `remote_unconfirmed`, `identity_unconfirmed`, `boot_unconfirmed`, `adapter_digest_mismatch`, `policy_mismatch`, mais qualquer razão de `blocked` numa consulta |

## Identidade e arranque

A prova é obrigatória nos dois modos. Antes de enviar, o adaptador lê a identidade da própria máquina e compara-a com o pedido. A derivação é a do agente do `fleet-compute`, escolhida em `machine`.

| `machine` | `externalId` | `bootId` |
| --- | --- | --- |
| `host` | `h1-` + resumo do ID da máquina, como o `fleet-host` | `b1-` + resumo da máquina e do arranque |
| `anthropic` | `ant-` + resumo da única sessão `CLAUDE_CODE_REMOTE_SESSION_ID` | ID de arranque bruto |
| `openai` | O do pedido. O UUID da tarefa não é visível na VM, por isso a identidade fixa-o | SHA-256 de `/proc/sys/kernel/random/boot_id` |

No macOS a máquina vem de `IOPlatformUUID` e o arranque de `kern.bootsessionuuid`. No Linux vêm de `/etc/machine-id` e `/proc/sys/kernel/random/boot_id`. Só os resumos saem do adaptador. Uma divergência devolve `blocked/identity_mismatch` ou `blocked/boot_mismatch`. Sem os identificadores devolve `blocked/identity_unavailable`. O `environmentId` é confirmado em `userdata/environment-id` do T3.

Numa consulta, a identidade volta a ser lida quando a CLI desapareceu e o T3 ainda mostra trabalho. Com outro arranque, o resultado é `uncertain/boot_changed`. Sem identidade legível, é `uncertain/boot_unconfirmable`.

## Configuração privada

Fica em `$FLEET_THREAD_HOME` ou, por omissão, em `~/.config/fleet/thread`. Num destino por SSH usa-se sempre a pasta por omissão do utilizador SSH. O adaptador bloqueia com `policy_insecure` se a pasta ou os ficheiros pertencerem a outro utilizador, forem ligações simbólicas, tiverem permissões para grupo ou outros, ou estiverem dentro de um repositório Git. Use `0700` na pasta e `0600` nos ficheiros. Nenhum ficheiro guarda tokens ou chaves.

| Ficheiro | Quem escreve | Conteúdo |
| --- | --- | --- |
| `policy.json` | Operador do destino | Autorizações: identidade → projeto, provider e modelo |
| `environments.json` | Operador | Ambientes locais com T3 e ambientes remotos por SSH |
| `jobs/<hash>/` | Adaptador, no destino | Registo do pedido, bloqueios e resultado. Guarda o resumo SHA-256 do prompt, nunca o texto |
| `remote/<hash>.json` | Adaptador, no controlador | Diário de envios remotos. Sem prompt |

### `policy.json`

Só é lida onde o T3 corre. Num ambiente remoto vale a política do destino.

```json
{"version": 1, "grants": [
  {"id": "g-2026-12-21-a", "issuedAt": "2026-12-21T09:00:00Z", "expiresAt": "2027-01-20T09:00:00Z",
   "environment": {"name": "worker-a", "generation": 3, "externalId": "h1-…", "environmentId": "env-a"},
   "project": "/home/fleet/work/relatorios",
   "provider": "claudeAgent", "model": "claude-opus-5-5"}
]}
```

Cada concessão liga uma identidade completa a um projeto, um provider e um modelo. O pedido nunca os escolhe. Nome, geração, `externalId` e `environmentId` têm de coincidir campo a campo. Mais de uma concessão válida para a mesma identidade devolve `grant_ambiguous`. Uma concessão inválida bloqueia a política inteira. A validade só é verificada no `submit`. Uma thread já enviada continua a ser acompanhada depois de a concessão expirar.

### `environments.json`

Cada entrada é local, com `machine` e `t3`, ou remota, com `ssh`.

```json
{"version": 1, "environments": [
  {"identity": {"name": "worker-a", "generation": 3, "externalId": "h1-…", "environmentId": "env-a"},
   "machine": "host",
   "t3": {"argv": ["/home/fleet/.t3/bin/t3"], "baseDir": "/home/fleet/.t3"},
   "port": 3773},
  {"identity": {"name": "vm-r", "generation": 1, "externalId": "h1-…", "environmentId": "env-r"},
   "ssh": {"target": "fleet@100.64.0.20", "hostKey": "ssh-ed25519 AAAA…",
           "sshPort": 22, "identityFile": "/Users/operador/.ssh/fleet_ed25519",
           "adapterPath": "/home/fleet/.local/bin/fleet-thread",
           "adapterDigest": "<sha256 do ficheiro instalado>",
           "policyDigest": "<sha256 da política do destino>"}}
]}
```

| Campo | Obrigatório | Uso |
| --- | --- | --- |
| `identity` | Sim | Tem de coincidir com o pedido. Nos ambientes locais, também com a concessão |
| `machine` | Local | `host`, `anthropic` ou `openai`. Define a prova de identidade e arranque |
| `t3.argv` | Local | Caminho absoluto da CLI do T3 nesta máquina |
| `t3.baseDir` | Local | Pasta de dados do T3. O adaptador lê `userdata/environment-id` e `userdata/statev2.sqlite` |
| `port` | Não | Antes de enviar, exige HTTP 200 em `http://127.0.0.1:<port>/`. Sem resposta devolve `blocked/t3_not_running` |
| `ssh.target`, `ssh.hostKey` | Remoto | Destino e chave pública do anfitrião, obtida pela consola da VM e não por `ssh-keyscan` |
| `ssh.sshPort`, `ssh.identityFile` | Não | A chave pessoal fica no disco do operador e nunca é copiada |
| `ssh.adapterPath` | Remoto | Caminho absoluto do `fleet-thread` instalado no destino |
| `ssh.adapterDigest`, `ssh.policyDigest` | Remoto | Valores fixados pelo operador, obtidos no destino com `fleet-thread --digests` |

## Modo remoto

O controlador não lê a política do destino nem os ficheiros do T3. Abre uma ligação SSH com as mesmas opções do `fleet-compute`:

- `-F /dev/null` e `known_hosts` temporário só com a chave fixada;
- `StrictHostKeyChecking=yes` e `BatchMode=yes`;
- sem reencaminhamento de agente, X11 ou portas;
- sem multiplexação e sem variáveis de ambiente enviadas.

O comando remoto é sempre `python3 -I -c <BOOTSTRAP> <adapterPath> <adapterDigest>`.

1. **Bootstrap.** Lê o `fleet-thread` instalado, calcula o SHA-256 e só executa esses bytes se coincidirem com `adapterDigest`. Caso contrário, devolve `blocked/adapter_digest_mismatch` sem correr nada.
2. **Envelope.** O stdin leva uma linha `{"fleetThreadRemote": 1, "policyDigest": …, "request": {…}}`. O pedido é o do contrato, sem segredos. O prompt segue dentro do pedido.
3. **Destino.** O `fleet-thread` remoto compara o resumo da sua `policy.json` e `environments.json` com `policyDigest`. Uma divergência devolve `policy_mismatch`. Depois trata o pedido em modo local, com a sua política e a prova da sua máquina e arranque. Recusa entradas `ssh` próprias com `remote_chain_refused`.
4. **Resposta.** Uma linha `fleet-thread-remote=1 {…}` com a versão do protocolo, o resumo do próprio ficheiro, o resumo da política, a prova `{externalId, bootId}` lida no destino e a resposta do contrato.
5. **Verificação no controlador.** A resposta tem de repetir exatamente a identidade do pedido. Se não for um `blocked` de `submit`, os dois resumos têm de coincidir com os fixados e a prova com o `externalId` do pedido. O `bootId` também tem de coincidir, salvo num `succeeded` ou `failed` já gravado. Qualquer divergência devolve `uncertain`.

Para fixar os valores, no destino:

```sh
~/.local/bin/fleet-thread --digests
# {"adapterDigest":"…","policyDigest":"…"}
```

Qualquer alteração da política no destino exige atualizar `policyDigest` no controlador. Até lá, `submit` fica `blocked` e as consultas ficam `uncertain`.

### Sem reenvio em caso de dúvida

O controlador grava um diário por `requestId` antes de abrir a ligação. Só considera que nada foi enviado quando o SSH falhou antes de executar o bootstrap (`host_key_mismatch`, `ssh_auth_failed`, `unreachable`, `python_missing`), quando o bootstrap recusou o ficheiro, ou quando o destino respondeu `blocked`. Nesses casos, um novo `submit` volta a enviar.

Em todos os outros casos, como ligação perdida, prazo esgotado ou resposta ilegível, o diário fica `forwarded`. Um `submit` repetido passa a ser uma consulta de estado. Se o destino não conhecer o pedido, o resultado é `uncertain/submission_unconfirmed` e nada é reenviado. O destino também é idempotente por `requestId`. Para repetir o trabalho, use um `requestId` novo.

## Como corre no T3

1. **Autorização.** Valida a pasta privada e o ambiente. Prova a máquina, o arranque e o ID do T3, e verifica a concessão. Confirma também que o projeto está registado no T3 (`projection_projects.workspace_root`) e que `settings.json` não desativa o provider.
2. **Registo prévio.** Grava o pedido com `phase: prepared`, o tipo de `machine` e a lista das threads que já existiam no projeto.
3. **Supervisor.** Lança um processo destacado que obtém `alive.lock`, marca `phase: sending` e só depois corre:

   ```sh
   t3 thread start <projeto> - --title "Fleet <hash>" --provider <p> --model <m> --wait --json --base-dir <baseDir>
   ```

   O prompt segue pelo stdin (`-`), por isso não aparece na lista de processos e um prompt que comece por `-` não é lido como opção. A CLI herda `alive.lock`. O bloqueio mantém-se enquanto o supervisor ou a CLI viverem. O ambiente da CLI tem só `HOME`, `PATH`, `LANG` e `T3CODE_HOME`. Variáveis como `CPA_POOL_KEY` não passam.

   O supervisor arranca numa sessão própria. Num destino remoto, continua quando a ligação SSH termina.
4. **Resposta ao `submit`.** O adaptador espera pelo sinal do supervisor, no máximo 15 s. Se o processo não arrancar, nada foi enviado e o resultado é `failed`. Se a CLI não existir, o resultado é `failed/t3_unavailable`.
5. **Fim.** O supervisor guarda o código de saída e, da resposta JSON, apenas `threadId` e `status`. A resposta completa é apagada.

## Prova do fim

O estado combina três fontes: o bloqueio do supervisor, o resultado da CLI e as tabelas `orchestration_v2_projection_threads`, `…_runs` e `…_messages` do `statev2.sqlite`, abertas só para leitura.

- **Identificação da thread.** Usa o `threadId` da CLI quando existe. Esse ID tem de pertencer ao projeto, ser novo e ter o provider autorizado. Sem ele, procura threads novas do projeto com o provider autorizado e a primeira mensagem do utilizador igual ao prompt. Uma só é adotada. Mais de uma devolve `thread_ambiguous`. Nenhuma, com o supervisor parado, devolve `submission_unconfirmed`. Se a thread aparecer mais tarde, a chamada seguinte adota-a.
- **`running`.** O bloqueio está ativo, ou uma execução está em `running`, `in_progress` ou `active`, ou há mensagens em streaming, no mesmo arranque.
- **`succeeded`.** O supervisor terminou e não há atividade. Se a CLI saiu com 0, tem de indicar `completed` para a mesma thread e a última execução no T3 também. Se a CLI morreu ou não deu resultado, basta a última execução estar `completed` no T3.
- **`failed/run_failed`.** A CLI saiu com 1 para esta thread, conforme a ajuda do T3 v0.1.17, e a última execução não está `completed` nem ativa.
- **`uncertain/awaiting_answer`.** A CLI saiu com 2: o agente espera uma resposta. A thread está parada mas não terminou.

## Limites e interfaces em falta

- **Não validado com T3 real nem SSH real.** A sintaxe de `thread start` com `-`, `--wait` e os códigos 1 e 2 vem da ajuda do T3 v0.1.17. O formato JSON de saída (`threadId`, `status`) e as colunas SQLite vêm dos testes de recuperação do projeto, feitos com o T3 v0.1.16. A leitura do prompt pelo stdin e os estados de execução que não sejam `completed` nem `running` ainda não foram observados. As opções SSH são as do `fleet-compute`, também testadas só com substitutos.
- **Formato da identidade.** O `fleet-compute` aceita apenas `externalId` `h1-…` e `bootId` `b1-…`. Aqui o formato depende de `machine`, para cobrir `anthropic` e `openai`. Se o Go impuser o formato `host`, só esse tipo funciona.
- **Confiança no destino.** O resumo do adaptador e a prova de arranque vêm do próprio destino, autenticado pela chave do anfitrião. Um destino comprometido pode mentir. O bootstrap garante apenas que os bytes executados são os fixados. O supervisor relê o ficheiro do disco depois dessa verificação.
- **Modelo.** O modelo é passado por `--model`, mas não é verificado no T3. Nenhuma coluna comprovada o guarda.
- **Sem cancelamento nem prazo.** A CLI documentada não interrompe threads. Matar o supervisor não para a execução no servidor. O Go deve manter a vaga ocupada enquanto houver `running` ou `uncertain`.
- **Execução órfã.** Se o servidor T3 cair a meio, a execução pode ficar `running` no SQLite. O adaptador devolve `running/cli_detached` no mesmo arranque e `uncertain/boot_changed` depois de um reinício, até o operador intervir.
- **Sem saltos.** Um destino remoto só corre o seu T3 local.
- **Projeto pré-registado.** O adaptador não cria projetos. Registe-o antes com `t3 project add`.
- **Sem login.** Nesta fase, o vínculo SSH só arranca e reconcilia threads. Não autentica agentes nem trata contas no destino.
- **Uma pasta privada por máquina.** O bloqueio por pedido e o diário remoto são locais a `FLEET_THREAD_HOME`. Duas máquinas controladoras para o mesmo destino só ficam protegidas pela idempotência do destino.

## Testes

Correm offline com uma CLI T3 sintética ([fake_t3.py](../adapters/thread/tests/fake_t3.py)) que escreve as mesmas tabelas SQLite. [harness.py](../adapters/thread/tests/harness.py) substitui a identidade da máquina por valores fictícios. [fake_remote.py](../adapters/thread/tests/fake_remote.py) faz de destino SSH: corre o bootstrap real localmente, com outro `HOME`, outra política e outro T3, e simula as falhas.

```sh
cd adapters/thread && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
```

Cobrem:

- validação do pedido, códigos de saída, pasta privada e identidade campo a campo;
- prova de máquina e arranque, incluindo `machine` em falta;
- concessões com prazo e ambíguas, projeto por registar, provider desativado e servidor parado;
- execução completa, prompt começado por `-`, reenvio idempotente e conflitos;
- falha da execução, espera de resposta e perda da CLI antes e depois de criar a thread;
- reconciliação pelo T3, ambiguidade, threads antigas ignoradas e `threadId` incoerente;
- mudança de arranque durante trabalho e consultas que nunca devolvem `blocked`.

No modo remoto cobrem:

- execução completa com a política do destino e reenvio idempotente;
- resumo do adaptador e da política divergentes, e destino sem concessão;
- arranque e máquina divergentes no destino;
- chave do anfitrião, autenticação, Python em falta e ligação recusada sem envio;
- ligação perdida antes e depois da chegada, sem reenvio;
- consultas com o destino inacessível;
- respostas forjadas de arranque e de identidade;
- resultado final após reinício do destino;
- recusa de saltos e endurecimento do comando SSH.
