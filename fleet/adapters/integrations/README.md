# Verificador de integrações · `fleet-integrations`

[Início](../../README.md) · [Operação](../../docs/operations.md) · [Máquinas próprias](../host/README.md) · [Malha](../mesh/README.md)

**Validado entre o Mac e a Linux Box 2 no RC30.** O executável prova, para uma máquina e uma geração, os requisitos do perfil que os adaptadores de fornecedor não cobrem: Agent Home, transporte privado, CPA e Desktop obrigatório. Configura apenas o que a política privada autoriza e devolve `ok` só com prova de cada requisito. A prova conjunta usou Tailscale, CPA Work e uma leitura MCP entre T3 de laboratório. O RC31 repetiu a verificação numa VM criada pela CLI na Anthropic com preparação assistida. Falta observar o Desktop gráfico.

É um ficheiro único. O `sha256` fixado em `integrations.sha256` na política do Go cobre todo o código, incluindo a sonda `sh` enviada ao destino. Requer Python 3.9 ou posterior no controlador e `sh` no destino.

## Contrato

O Go chama o executável com a ação `integrations` depois de `verify`, quando o perfil tem `cpa`, `transport`, `desktop: required` ou `agentHomeSync`. O stdin recebe a chamada completa, com o perfil resolvido inteiro:

```json
{"version": 1, "action": "integrations", "requestId": "step-…", "name": "worker-03",
 "generation": 2, "provider": "ssh", "externalId": "h1-…", "environmentId": "…",
 "port": 3773, "target": "operator@worker-03", "bootId": "b1-…",
 "profile": {"name": "default", "digest": "…", "os": "linux", "tools": {"git": "required"},
             "agents": {"claude": "required"}, "agentHomeSync": true, "revision": "<sha de 40 ou 64>",
             "transport": "tailscale", "server": "required", "desktop": "required", "peers": "",
             "scope": "", "cpa": "work", "autoRecover": true, "replace": false}}
```

- Todos os campos são obrigatórios, exceto `target`. `bootId` é obrigatório. Chaves desconhecidas, chaves duplicadas, tipos errados, `source`, `destination` ou `scope` no topo dão `failed/invalid_request`. Os mapas `tools` e `agents` aceitam `null`, como o Go os serializa.
- Um perfil sem nenhum dos quatro requisitos dá `failed/no_requirements`. Nada é verificado sem algo para provar.
- `digest` aceita `sha256:<hex>`, o formato do Go, ou o hexadecimal simples.

### Verificação prévia

Antes de `create`, o Go envia a ação `preflight` com o mesmo formato, sem `bootId` e com `externalId` e `environmentId` vazios. Um ID presente dá `failed/invalid_request`. O verificador não contacta o destino, não executa ferramentas e não escreve recibos. Lê a política e o estado, e verifica o SHA-256 da rota `exec`, do Tailscale do controlador e do comando do Desktop. Devolve `ok/preflight_ready` com `verified: false`, ou o primeiro bloqueio: `machine_unapproved`, `provider_mismatch`, `generation_mismatch`, `stale_generation`, `integration_turn_scoped`, `transport_unapproved`, `transport_tool_unapproved`, `cpa_pool_unapproved`, `cpa_no_clients`, `desktop_unapproved`, `desktop_pairing_unavailable` ou um erro de ferramenta. Ver [provisionamento](../../docs/provision.md).

### Auditoria antes da adoção

A ação `cpa-renew` usa o mesmo pedido de `integrations` e só renova a autorização CPA desta geração. O Go envia-a a partir do gestor eleito, para máquinas indicadas explicitamente. Uma resposta `ok` acrescenta `expiresAt`. Ver [renovação automática](../../docs/renewal.md).

A ação `audit` diagnostica uma máquina própria (`local` ou `ssh`) antes de a adotar, só com leituras. O Go não a envia. O operador corre-a à mão com o mesmo pedido de `integrations`, incluindo `bootId`, e `"action": "audit"`:

```sh
adapters/integrations/fleet-integrations < pedido-audit.json
```

- **Identidade fixa completa.** Exige a entrada de `machines` com a mesma geração e com `provider`, `externalId`, `environmentId` e `machine`. Não usa `provision` nem admite gerações. Uma entrada em falta, divergente ou sem `machine` é recusada sem contactar o destino: `machine_unapproved`, `provider_mismatch`, `generation_mismatch`, `identity_mismatch`, `environment_mismatch`, `identity_unpinned` ou `target_mismatch`. Uma geração anterior à registada no estado dá `stale_generation`.
- **Identidade antes de tudo.** A primeira sonda só lê identidade e arranque. Qualquer divergência observada (ambiente T3, `m1-`, `h1-`, marcador, `bootId`) é recusada antes de sondar Agent Home, Tailscale, CPA ou Desktop. A sonda final tem de ver o mesmo arranque e o mesmo ambiente. Caso contrário devolve `boot_changed` sem `checks`.
- **Marcador.** Só aqui um marcador ausente é aceite e fica assinalado em `checks.marker` como `blocked/marker_missing`. Um marcador presente tem de coincidir, como no caminho normal. `integrations` continua a exigir o marcador (`not_adopted`).
- **Sem efeitos.** Ignora `apply`. Não corre o worker do Agent Home nem `harness add`, não cria nem altera o marcador e não escreve no estado: sem recibos, sem `generations.json`, sem `admitted.json`, sem bloqueios. Só lê `generations.json` se o estado já existir. As leituras são as do caminho normal: a sonda, o Tailscale do controlador com `status` e `ping`, o pedido HTTP sem credenciais ao pool e `t3_environment_read` no Desktop.
- **Resposta.** Com a auditoria concluída, `status` é sempre `blocked`, `reason` é `audit_only`, `verified` é `false` e `checks` tem um objeto `{status, reason}` por verificação: `identity`, `marker` e cada requisito do perfil. Nunca traz IDs, endereços, URLs, revisões nem provas. A saída é 3. Um fornecedor cloud dá `failed/audit_unsupported` com saída 2.

```json
{"version": 1, "status": "blocked", "reason": "audit_only", "verified": false,
 "checks": {"identity": {"status": "ok", "reason": "identity_verified"},
            "marker": {"status": "blocked", "reason": "marker_missing"},
            "agentHome": {"status": "ok", "reason": "revision_applied"},
            "transport": {"status": "blocked", "reason": "transport_login_required"},
            "cpa": {"status": "ok", "reason": "cpa_profiles_verified"},
            "desktop": {"status": "blocked", "reason": "desktop_link_missing"}}}
```

O stdout recebe uma única linha JSON, com menos de 16 KiB, e o stderr fica vazio.

```json
{"version": 1, "status": "ok", "reason": "verified", "verified": true,
 "externalId": "h1-…", "environmentId": "…", "bootId": "b1-…"}
```

- Em `ok`, `externalId`, `environmentId` e `bootId` repetem exatamente os do pedido, depois de comprovados no destino.
- Fora de `ok`, a resposta só tem `version`, `status`, `reason` e `verified: false`. Nunca devolve IDs observados, para não substituir identidades no inventário. O Go fica em `blocked/integration_proof_required`.
- `reason` é a razão do requisito mais grave. A ordem de gravidade é `uncertain`, `failed`, `blocked`.

| Saída | `status` | Significado |
| --- | --- | --- |
| 0 | `ok` | Todos os requisitos provados |
| 2 | `failed` | Pedido ou perfil inválido. Nada foi executado |
| 3 | `blocked` | Falta política, prova, identidade ou ação do operador |
| 4 | `failed` | Conflito ou falha confirmada |
| 5 | `uncertain` | Uma configuração pode ter ocorrido sem confirmação. Repetir com o mesmo `requestId` volta a verificar antes de agir |

## Provas por requisito

Cada requisito tem a sua prova no recibo privado `receipts/<requestId>.json`. A resposta ao Go só resume. Um requisito sem prova registada conta como `blocked/proof_missing`.

| Requisito | Quando | Prova exigida |
| --- | --- | --- |
| `identity` | Sempre, antes de tudo | Ver [Identidade](#identidade-geração-e-arranque) |
| `agentHome` | `agentHomeSync: true`, em qualquer fornecedor, incluindo cloud | `~/.agents` no destino é um clone Git real, em `main`, sem alterações nem ficheiros por seguir, com `HEAD` igual a `revision`. Com `distribution` na política, o `origin` do clone tem de ser o URL aprovado (`agent_home_origin`) |
| `transport` | `transport: tailscale` | No destino, `tailscale status --json --peers=false` com `Running`, `Online`, tailnet, nome DNS e endereço fixados. No controlador, o Tailscale fixado vê o mesmo tailnet e exatamente um par com a mesma chave de nó e o mesmo endereço. `tailscale ping --c=1 --timeout=5s` responde `pong` |
| `cpa` | `cpa: <pool>` | O pool tem URL privado aprovado. No destino, `agent-home harness` planeia `<agente>-<pool>` com esse URL e `agent-home harness --check` confirma o mesmo `environmentId`, perfil em `ok`, sem `issues` nem `authUnknown`, para cada agente `claude`, `codex` ou `opencode` obrigatório do perfil. Depois, o destino abre `<url>/v1/models` sem credenciais e recebe HTTP 200, 401 ou 403. Com `cpaAuth: "grant"`, ver [autorização limitada](#cpa-por-autorização-limitada) |
| `desktop` | `desktop: required` | O T3 do Desktop, por MCP em loopback, lê o seu próprio `environmentId` fixado e depois lê o ambiente do pedido por `t3_environment_read`, um pedido autenticado pela ligação existente. Se o destino for o próprio Desktop, basta a primeira leitura |

Os agentes opcionais ficam registados no recibo e não bloqueiam. Outros agentes, como `agy`, ficam fora do CPA. Um perfil CPA sem nenhum destes três agentes dá `cpa_no_clients`.

### Identidade, geração e arranque

Todas as sondas, incluindo a final, repetem esta prova. Uma falha impede qualquer configuração ou verificação seguinte.

- **Política.** O pedido tem de coincidir com a entrada da máquina em `provider`, `generation`, `externalId` e `environmentId`. A política fixa também `machine`, a impressão `m1-` do ID da máquina.
- **Ambiente T3.** O ID do destino tem de ser igual ao pedido. Na Anthropic, a sonda usa exclusivamente `~/.local/share/fleet/NOME-gGERAÇÃO/t3/userdata/environment-id` e recusa ligações simbólicas. Noutros destinos lê `~/.t3/userdata/environment-id`.
- **Máquina.** `m1-` é o SHA-256 de `/etc/machine-id` ou do `IOPlatformUUID`. Em `local` e `ssh`, `externalId` tem de ser também o `h1-` do adaptador de máquinas. Na Anthropic, se a sonda vir `CLAUDE_CODE_REMOTE_SESSION_ID`, `externalId` tem de ser `ant-` com o SHA-256 da sessão. Na OpenAI o ID da tarefa só é fixado pela política.
- **Geração.** Em `local` e `ssh` o marcador `~/.local/state/fleet/host-marker` tem de existir com o mesmo nome, geração e `externalId`. Na cloud, um marcador presente tem de coincidir. O estado privado guarda a maior geração comprovada por máquina e recusa gerações anteriores com `stale_generation`.
- **Arranque.** O `bootId` observado, derivado como o adaptador do fornecedor, tem de ser igual ao do pedido: `b1-` em `local` e `ssh`, `boot_id` bruto na Anthropic e SHA-256 do ficheiro `boot_id` na OpenAI. O arranque é lido no início e no fim de cada sonda. A sonda final, depois de todas as verificações, tem de ver o mesmo arranque e o mesmo ambiente. Caso contrário, devolve `boot_changed` e as provas anteriores deixam de contar.

## Configuração

Só com identidade provada e com autorização em `apply`. Por omissão nada é aplicado.

| Requisito | Autorização | Efeito | Idempotência |
| --- | --- | --- | --- |
| `agentHome` | `apply.agentHome` | Só perante `revision_mismatch` com clone limpo em `main`. Chama o worker existente `~/.agents/fleet/tool.py worker` com a revisão e o `environmentId`. O worker recusa revisões não publicadas e hooks por aprovar | O worker não altera nada com a revisão já aplicada. A verificação seguinte decide |
| `agentHome` | `apply.agentHomeInstall` | Só perante `agent_home_missing`, ou seja, `~/.agents` ausente. Clona a [distribuição fixada](#instalação-a-partir-da-distribuição) | Nunca toca num caminho existente. A repetição vê o clone e não instala |
| `cpa` | `apply.cpaGrant` | Só com `cpaAuth: "grant"`. Emite e entrega a [autorização limitada](#cpa-por-autorização-limitada) | Uma autorização registada, válida e presente no destino não é reemitida |
| `cpa` | `apply.cpa` | Para cada agente obrigatório com perfil em falta ou divergente, corre `agent-home harness add <agente>` no destino | O comando do Agent Home compara o plano com o T3 antes de instalar |
| `transport` | — | Nenhum. Um nó parado ou sem sessão devolve `transport_stopped` ou `transport_login_required` | — |
| `desktop` | — | Nenhum. O emparelhamento usa códigos de uso único e fica com o operador ou com a malha | — |

Antes de cada efeito o recibo regista a intenção. Depois de qualquer efeito, o adaptador repete a sonda completa e avalia tudo de novo, sem segunda aplicação. Sem resposta do worker ou do `harness add`, o resultado é `uncertain`.

## Política privada

Fica em `~/.config/fleet/integrations/config.json`. O estado fica em `~/.local/state/fleet/integrations`. O Go só passa `HOME`, `PATH` e `LANG`, por isso valem estes caminhos. `FLEET_INTEGRATIONS_HOME` e `FLEET_INTEGRATIONS_STATE` servem apenas para testes manuais.

A pasta e o ficheiro têm de pertencer ao utilizador, com modos `0700` e `0600`, sem ligações simbólicas e fora de qualquer repositório Git. Caso contrário, devolve `config_insecure`. Chaves desconhecidas dão `config_invalid`. Ver o [exemplo fictício](integrations.example.json).

| Campo | Uso |
| --- | --- |
| `machines.NOME` | `provider`, `generation`, `externalId`, `environmentId` e `machine` aprovados para uma geração. Uma nova geração exige nova entrada |
| `machines.NOME.route` | `local`, só para `provider: local`. `ssh` com `target`, `hostKey`, `port` e `identityFile` opcionais. `exec` com `argv` e `sha256` de um executável do operador que corre `sh -s -- …` no destino e passa stdin e stdout |
| `machines.NOME.transport` | `tailnet`, `dnsName` dentro do tailnet e `address` em `100.64.0.0/10` ou `fd7a:115c:a1e0::/48` |
| `pools.REF.url` | Origem HTTP do pool com porta, sem credenciais nem caminho. O anfitrião tem de ser privado: tailnet, RFC 1918, loopback ou `*.ts.net`. Caso contrário, devolve `cpa_route_public` |
| `controller.tailscale` | `path` e `sha256` da CLI do Tailscale no controlador |
| `desktop` | `environmentId` do Desktop, `mcpUrl` em loopback e `tokenCommand` com `argv` e `sha256`. O comando imprime um bearer token, que só fica em memória |
| `pools.REF.grant` | `argv` e `sha256` do emissor de autorizações do operador para este pool |
| `distribution` | `url` e `revision` da distribuição Git do Agent Home aprovada pelo operador |
| `apply` | `agentHome`, `cpa`, `agentHomeInstall`, `cpaGrant` e `cpaRenew`, falsos por omissão |
| `machines.NOME.cpaAuth`, `provision.NOME.cpaAuth` | `harness`, por omissão, ou `grant` |
| `machines.NOME.cpaRenew`, `provision.NOME.cpaRenew` | `true` autoriza a [renovação automática](../../docs/renewal.md) desta máquina. Só com `cpaAuth: "grant"` |
| `pools.REF.renewBeforeSeconds` | Janela de renovação entre 1800 e 43200 segundos, 7200 por omissão. Só num pool com `grant` |
| `pools.REF.grantState` | `local`, por omissão, ou `issuer`. Com `issuer`, o [emissor partilhado](../issuer/README.md) guarda o estado das autorizações e outro coordenador retoma. Só num pool com `grant`. Ver [estado no emissor](../../docs/renewal.md#estado-no-emissor-partilhado) |
| `provision.NOME` | Modelo para gerações criadas pelo Fleet: `provider` (`anthropic`, `local` ou `ssh`), `route` como numa máquina, `transport` com `tailnet`, `dnsName` e `address` opcional, `desktopPairing: "operator"` e `cpaAuth` opcionais |

### Admissão pelo modelo

Sem entrada em `machines` para a geração pedida, o modelo do nome admite a geração nova. A sonda tem de derivar o ID externo de forma independente, pela sessão Anthropic ou pelo `h1-` com marcador. Caso contrário devolve `admission_unproven`. A primeira prova de identidade fixa em `admitted.json`, no estado, o ID externo, o ambiente, a impressão `m1-` observada e, depois de provado, o endereço do tailnet. As provas seguintes têm de coincidir. Uma geração anterior à admitida dá `stale_generation`. A OpenAI dá `integration_turn_scoped`, porque a tarefa termina com o turno.

Cada executável externo é aberto pelo caminho real, tem de ser um ficheiro regular sem escrita para grupo ou outros e pertencer ao utilizador ou à raiz. O SHA-256 é verificado antes de cada execução. Argumentos com aspeto de segredo (`tskey-`, `sk-`, `ghp_`, `Bearer`, JWT) dão `config_secret`.

O SSH segue as regras do [adaptador de máquinas](../host/README.md): `known_hosts` temporário só com a chave fixada, `StrictHostKeyChecking=yes`, sem `~/.ssh/config`, proxy, reencaminhamentos ou multiplexação.

Para obter `machine`, depois de configurar a rota, corre `adapters/integrations/fleet-integrations --identify NOME`. Lê a sonda sem efeitos e imprime `machine`, o `environmentId` observado e o `h1-` correspondente. Compara estes valores com a consola da máquina antes de os fixar.

### Instalação a partir da distribuição

Para uma VM vazia, sem `~/.agents`. Exige `apply.agentHomeInstall` e `distribution`, e a revisão da distribuição tem de ser a do perfil. Caso contrário devolve `distribution_unapproved` ou `distribution_revision_mismatch`, já em `preflight` e sem contactar o destino.

- **URL.** `https` com caminho, `http` só para um anfitrião privado (`distribution_route_public`) ou `file://` absoluto. Sem utilizador, palavra-passe, query, fragmento, `%`, `..` ou aspeto de segredo. O operador fixa `revision`, um commit de 40 ou 64 hexadecimais. SSH não é aceite, porque usaria chaves do destino.
- **Clone.** Numa pasta temporária em `HOME`, com `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, sem pedidos de credenciais, sem `credential.helper`, sem redirecionamentos HTTP, com `transfer.fsckObjects` e só o protocolo do URL. Clona `main` sem tags nem submódulos. `revision` tem de existir e pertencer à história de `main` (`distribution_revision_missing`). O `main` local fica nessa revisão, mesmo que a distribuição já tenha avançado. Só move a pasta para `~/.agents` se o caminho continuar ausente.
- **Prova.** A sonda seguinte decide pelo critério de `agentHome`, incluindo o `origin`. O recibo guarda `installed` com o estado da sonda. Uma resposta perdida dá `uncertain/agent_home_install_unconfirmed`. A repetição encontra o clone e não volta a instalar.
- **Fora do âmbito.** Não corre `agent-home bootstrap`, não instala plugins nem MCP e não escreve no T3. Um clone existente, sujo, noutra revisão ou de outro `origin` nunca é substituído.

### CPA por autorização limitada

Com `cpaAuth: "grant"` na máquina ou no modelo, o CPA prova-se com uma chave emitida para esta geração e não com os perfis do Agent Home. `harness add` copiaria a chave do pool. Neste modo nunca corre `harness add` nem lê `agent-home harness`.

- **Emissor.** `pools.REF.grant` fixa um executável do operador. Só com `apply.cpaGrant`, o verificador chama `ARGV… issue NOME GERAÇÃO ENVIRONMENTID POOL` e espera uma linha JSON exata: `{"version":1,"pool":"work","grant":"<id>","key":"<chave>","expiresAt":"AAAA-MM-DDTHH:MM:SSZ"}`. A validade tem de estar entre dez minutos e 24 horas (`cpa_grant_invalid`). Saída diferente de 0 dá `cpa_grant_unavailable` e timeout dá `uncertain/cpa_grant_unconfirmed`. O emissor deve devolver a mesma autorização para a mesma geração enquanto for válida, aceitar a chave só nesse pool e revogá-la quando a geração for substituída. O verificador não o consegue confirmar.
- **Registo e entrega.** Antes de entregar, o verificador guarda em `grants.json` a geração, o ambiente, o ID externo, o pool, o ID da autorização, o SHA-256 da chave e a validade. A chave segue só no stdin da sonda, como variável do shell não exportada. Fica em `~/.local/state/fleet/cpa/POOL.key`, ou em `~/.local/share/fleet/NOME-gGERAÇÃO/cpa/` na Anthropic, com modos `0700` e `0600`. A sonda recusa ligações simbólicas e exige que a chave seja um ficheiro regular do utilizador com modo `0600` e um único vínculo físico.
- **Prova.** O destino pede `<url>/v1/models` sem chave e recebe 401 ou 403. Pede de novo com `Authorization: Bearer`, passado ao `curl` por `--config -` e não em argumentos, e recebe 200 com pelo menos um modelo. Responde `cpa_grant_verified`. O pool sem autenticação dá `cpa_auth_not_enforced`. A chave recusada dá `cpa_grant_rejected` e o catálogo vazio dá `cpa_models_missing`.
- **Só chaves emitidas aqui.** Uma chave no destino cuja impressão não corresponda à autorização registada para esta geração nunca conta. Sem `apply.cpaGrant` devolve `cpa_grant_missing`, `cpa_grant_unrecognized` ou `cpa_grant_expired`. Com `apply.cpaGrant`, só instala numa localização livre ou renova uma autorização reconhecida. A impressão do endereço do pool também tem de coincidir. Uma chave desconhecida bloqueia a operação antes de qualquer pedido HTTP ou substituição. `preflight` recusa `cpa_grant_unapproved` sem emissor e `cpa_grant_not_allowed` sem `apply.cpaGrant`, e verifica o SHA-256 do emissor.
- **Auditoria.** Lê `grants.json` sem escrever. Não emite nem entrega. Faz os dois pedidos ao pool com a chave já presente.
- **Revogação e renovação.** Uma autorização marcada como revogada para esta geração dá `cpa_grant_revoked` e nunca é reemitida. Uma renovação por confirmar (`cpa_renewal_pending`) ou uma autorização perdida ainda válida (`cpa_renewal_orphaned`) também impede nova emissão. A ação `cpa-renew`, pedida pelo gestor Fleet, renova antes do fim sem repetir uma emissão incerta. Ver [renovação automática](../../docs/renewal.md).
- **Estado partilhado.** Com `grantState: "issuer"`, `issue` leva também o ID externo e a impressão `m1-`. Antes de emitir ou de provar, o verificador consulta o emissor com `lookup` e substitui o registo local pela resposta. Um registo que o emissor não conhece nunca conta. Uma geração que o emissor deu por retirada antes da primeira emissão (`retired`) dá `cpa_grant_revoked`. Sem resposta do emissor, só a prova de uma chave já registada continua. Emitir dá `cpa_grant_state_unavailable`. Uma identidade diferente da emissão dá `cpa_grant_state_mismatch`.

## Segredos

- O pedido, a política, os argumentos, o recibo e a resposta não contêm tokens, chaves, cookies ou códigos de emparelhamento. O token do Desktop só segue no cabeçalho HTTP em loopback.
- A sonda nunca devolve o ID bruto da sessão Anthropic, apenas o SHA-256. O ID da máquina só sai em `--identify` na forma `m1-`. O recibo guarda apenas impressões curtas, como os primeiros 16 hexadecimais do SHA-256 da chave de nó.
- A chave de uma autorização limitada só existe na memória do verificador entre a resposta do emissor e a entrega por stdin. O recibo e o estado guardam o ID da autorização e o SHA-256 da chave.
- A verificação CPA no modo `harness` não usa a chave do cliente. Lê os perfis através do Agent Home, que confirma no T3 que as variáveis sensíveis estão protegidas.
- Os processos filhos recebem só `HOME`, `PATH` e o locale. `CPA_POOL_KEY` e outras variáveis do controlador não passam.

## Concorrência e idempotência

- Um bloqueio por máquina em `locks/NOME.lock` serializa os pedidos. Ao fim de 30 segundos devolve `blocked/busy`.
- O recibo é guardado por `requestId` com o SHA-256 do pedido canónico. O mesmo `requestId` com outro conteúdo dá `failed/request_conflict`. A repetição do mesmo pedido verifica tudo de novo e incrementa `attempt`. As intenções de configuração anteriores ficam no recibo.
- As verificações são só de leitura, à exceção de um `t3_environment_read` no Desktop, de um pedido HTTP sem credenciais ao pool e, no modo `grant`, de um pedido autenticado a `/v1/models`.

## Razões

| Grupo | Razões |
| --- | --- |
| Pedido | `invalid_request`, `invalid_profile`, `no_requirements`, `request_conflict`, `unsafe_argument`, `preflight_ready`, `audit_only`, `audit_unsupported` |
| Admissão | `admission_unproven`, `integration_turn_scoped`, `desktop_pairing_unavailable` |
| Política | `not_configured`, `config_insecure`, `config_invalid`, `config_secret`, `machine_unapproved`, `target_mismatch`, `state_insecure`, `state_invalid`, `busy`, `tool_unavailable`, `tool_insecure`, `tool_digest_mismatch` |
| Identidade | `provider_mismatch`, `identity_unpinned`, `identity_verified`, `marker_verified`, `marker_missing`, `identity_unavailable`, `identity_mismatch`, `t3_identity_missing`, `environment_mismatch`, `not_adopted`, `marker_invalid`, `marker_mismatch`, `stale_generation`, `generation_mismatch`, `boot_unavailable`, `boot_mismatch`, `boot_changed`, `probe_incomplete`, `timeout`, `unreachable`, `proof_missing` |
| Agent Home | `agent_home_missing`, `agent_home_dirty`, `agent_home_branch`, `agent_home_origin`, `revision_mismatch`, `agent_home_blocked`, `agent_home_attention`, `agent_home_unconfirmed`, `distribution_unapproved`, `distribution_route_public`, `distribution_revision_mismatch`, `distribution_revision_missing`, `distribution_unreachable`, `agent_home_git_missing`, `agent_home_install_failed`, `agent_home_install_unconfirmed` |
| Transporte | `transport_unapproved`, `transport_not_private`, `transport_tool_unapproved`, `transport_unavailable`, `transport_login_required`, `transport_stopped`, `transport_offline`, `tailnet_mismatch`, `transport_identity_mismatch`, `controller_transport_unavailable`, `transport_peer_missing`, `transport_unreachable` |
| CPA | `cpa_pool_unapproved`, `cpa_route_public`, `cpa_no_clients`, `cpa_tool_unavailable`, `cpa_check_unavailable`, `cpa_profile_missing`, `cpa_route_mismatch`, `cpa_profile_mismatch`, `cpa_auth_unconfirmed`, `cpa_profile_unverified`, `cpa_unreachable`, `cpa_apply_failed`, `cpa_apply_unconfirmed`, `cpa_grant_unapproved`, `cpa_grant_not_allowed`, `cpa_grant_missing`, `cpa_grant_unrecognized`, `cpa_grant_expired`, `cpa_grant_unavailable`, `cpa_grant_invalid`, `cpa_grant_unconfirmed`, `cpa_grant_install_failed`, `cpa_grant_rejected`, `cpa_auth_not_enforced`, `cpa_models_missing`, `cpa_grant_verified`, `cpa_grant_current`, `cpa_grant_renewed`, `cpa_grant_revoked`, `cpa_renewal_not_allowed`, `cpa_renewal_unsupported`, `cpa_renewal_unapproved`, `cpa_renewal_no_grant`, `cpa_renewal_pending`, `cpa_renewal_orphaned`, `cpa_renewal_unconfirmed`, `cpa_renewal_invalid`, `cpa_renewal_refused`, `cpa_grant_state_unavailable`, `cpa_grant_state_mismatch` |
| Desktop | `desktop_unapproved`, `desktop_token_unavailable`, `desktop_rejected`, `desktop_unreachable`, `desktop_identity_mismatch`, `desktop_link_missing`, `desktop_link_mismatch`, `desktop_error`, `desktop_linked`, `desktop_local` |

## Limites

- **Sem ensaio real.** Os formatos de `tailscale status --json` e `tailscale ping` vêm da documentação da CLI. Os de `agent-home harness` e `--check` vêm de `~/.agents/bin/harness.mjs`. O `t3_environment_read` remoto segue a prova da [malha](../mesh/README.md). Nenhum foi exercitado aqui contra serviços reais.
- **Rota cloud.** Não existe acesso de shell genérico às VMs Anthropic ou OpenAI. A rota `exec` delega no operador um executável fixado por SHA-256. A sonda nessa rota tem de correr na mesma VM e no mesmo utilizador do T3. O verificador não o consegue distinguir de um proxy que responda com dados copiados, além do que as impressões `m1-`, o `bootId` e o ambiente T3 já excluem.
- **Transporte privado.** Prova que o nó está no tailnet fixado, que é o mesmo nó visto pelo controlador e que o caminho responde agora. Não prova que o T3 ou o CPA estejam inacessíveis fora do tailnet, por exemplo através de Funnel ou de uma porta pública.
- **CPA.** A prova de autenticação e do catálogo de modelos vem do T3 através de `harness --check`, que aceita leituras até sete dias. O pedido HTTP sem credenciais prova apenas que um serviço HTTP responde no endereço privado do pool, não que seja o CPA desse pool.
- **Desktop.** Exige um ambiente já ligado no Desktop. O verificador não emparelha nem renova ligações. O nível de acesso da ligação não é verificado.
- **Instalação.** Só clona. Sem `agent-home bootstrap`, a VM fica sem plugins, MCP e perfis T3. A integridade vem do commit fixado e do `fsck` do Git. Não há assinatura da distribuição. A verificação de ausência e o `mv` final não são atómicos. Um processo terminado à força pode deixar `~/.fleet-agent-home.*`.
- **Autorização CPA.** A limitação ao pool, à geração e à validade é garantida pelo emissor do operador, não pelo verificador. O verificador prova que o pool recusa pedidos anónimos e aceita a chave emitida, a partir do destino. Não prova que os agentes da VM usem essa chave, porque o Agent Home ainda não cria perfis T3 a partir dela. A chave fica em claro num ficheiro `0600` na VM. O verificador não revoga autorizações, exceto, no modo partilhado, a chave de uma renovação que não chegou ao destino.
- **Agent Home.** Fora da instalação numa pasta ausente, não clona o Agent Home nem resolve alterações locais. O nome Fleet tem de coincidir com o do inventário do Agent Home, porque é esse o nome enviado ao worker.
- **`harness add`.** Atua sobre todos os pools do agente indicado no destino, não só sobre o pool do perfil. Por isso `apply.cpa` é falso por omissão.
- **TOCTOU.** O SHA-256 é verificado imediatamente antes de executar o caminho real, mas uma substituição entre a verificação e a execução não é detetada.
- **Recibos.** Não há limpeza automática de `receipts/`.
- **Auditoria.** Não deixa recibo nem usa o bloqueio por máquina, por isso não tem idempotência por `requestId` e pode correr ao mesmo tempo que um `integrations`. Um `ok` num requisito vale só para aquele arranque e não substitui a prova de `integrations` depois da adoção. Não prova que a máquina seja a mesma depois de criar o marcador.

## Notas para o lado Go

- `bootId` no topo do pedido é obrigatório em `integrations`. Sem ele, o pedido é recusado. Em `preflight` tem de faltar.
- A resposta só traz IDs em `ok`, todos iguais aos do pedido. O `accept` atual aceita-os sem alterar o inventário.
- O verificador trata `agentHomeSync` e `revision` em qualquer fornecedor. Se o Go também os enviar ao adaptador do fornecedor, a prova é repetida sem conflito.
- O nome do executável e o seu `sha256` vão em `integrations.path` e `integrations.sha256` da política. A pasta `tests/` não é executada pelo Go.

## Testes

Correm offline. O mundo externo é simulado: destino, Tailscale, MCP do Desktop e pool. A sonda `sh` real corre uma vez num `HOME` descartável, com `tailscale`, `agent-home` e worker do Agent Home falsos e um repositório Git local.

```sh
cd adapters/integrations
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
```

`test_rc30.py` cobre a instalação numa VM vazia simulada e, com a sonda `sh` real num `HOME` descartável e uma distribuição Git local, o clone, a repetição, a versão errada ou ausente, o protocolo fora do aprovado e uma configuração Git global ignorada. Cobre também a autorização CPA: emissão, entrega por stdin, prova autenticada com um `curl` falso, ausência de autorização, chave alheia, expiração, respostas inválidas do emissor, pool sem autenticação, entrega perdida, auditoria sem emissão e ausência da chave em argumentos, recibos e estado.

`test_issuer_state.py` cobre o modo partilhado com dois coordenadores e o núcleo real do `fleet-issuer`: retoma sem estado local, identidade divergente, geração antiga no emissor, renovação de outro coordenador recente, perdida ou já entregue, confirmação perdida, emissão repetida por outro coordenador, emissor sem resposta, revogação pelo operador, registo desconhecido do emissor, falha da gestão do pool e política.

`test_renewal.py` cobre a ação `cpa-renew`: verificação fora da janela, renovação com entrega e prova, janela configurável, repetição do mesmo pedido, opt-in, identidade e geração, ausência de primeira emissão, chave alheia, expiração, revogação pelo emissor e pelo pool, recusa, emissão incerta reconciliada por `status`, autorização perdida, entrega perdida ou recusada e respostas do emissor fora do contrato.

Os restantes testes cobrem a auditoria sem efeitos nem estado, validação estrita do pedido e do perfil, permissões e chaves da política, segredos em argumentos, digest das ferramentas, identidade por fornecedor, geração por marcador e por estado, `bootId` e mudança de arranque durante a verificação, cada falha de transporte, CPA e Desktop, aplicação autorizada e não autorizada, efeito incerto, idempotência por `requestId` e ausência de segredos e IDs brutos na resposta e no recibo.
