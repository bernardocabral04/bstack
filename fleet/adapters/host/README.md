# Adaptador de máquinas próprias · `fleet-host`

[Início](../../README.md) · [Arquitetura](../../docs/architecture.md) · [CLI e perfis](../../docs/cli-and-profiles.md)

**Verificado no Mac com um T3 descartável. O transporte SSH foi testado com um substituto local.** O adaptador integra uma máquina local ou acessível por SSH. A confiança vem só da configuração privada do operador: chave do anfitrião fixada, nome esperado e, depois da primeira leitura, a identidade opaca da máquina. O pedido e o perfil nunca acrescentam comandos, chaves ou destinos.

O resultado `t3_stopped` requer identidade e geração confirmadas, processo ausente, ausência de resposta HTTP e o serviço configurado parado segundo systemd ou launchd. Um erro HTTP isolado não autoriza reinício.

## Protocolo

A CLI do Fleet chama `adapters/host/fleet-host` com um pedido em stdin. O stdout recebe sempre um único documento JSON numa linha. O stderr fica vazio. Requer Python 3.9 ou posterior no controlador e `sh` no destino.

```json
{"version": 1, "action": "verify", "requestId": "build-184", "name": "worker-03",
 "generation": 2, "provider": "ssh", "target": "operator@worker-03.example.net",
 "externalId": "h1-…", "environmentId": "…", "port": 3773,
 "profile": {"tools": {"git": "required"}, "agents": {"claude": "required"},
             "revision": "<sha de 40 ou 64>", "agentHomeSync": true, "server": "required",
             "desktop": "optional", "scope": "full-access", "peers": "approved-executors",
             "cpa": "work", "transport": "tailscale", "os": "linux"}}
```

```json
{"version": 1, "status": "ok", "reason": "ready", "externalId": "h1-…",
 "environmentId": "…", "bootId": "b1-…", "verified": true}
```

- Chaves desconhecidas no pedido, no perfil ou na configuração são recusadas. `profile` é o perfil já resolvido pela CLI, com chaves em lowerCamelCase.
- `tools` aceita `git`, `gh`, `node`, `bun`, `docker`, `python`, `chromium` e `xcode`. `agents` aceita `claude` e `codex`. Cada nome corresponde a executáveis fixos no adaptador. Os valores são `required` ou `optional`.
- `externalId` e `bootId` são resumos SHA-256 do identificador da máquina e do arranque. Não revelam o valor original. `environmentId` é o ID T3 observado.
- `verified` só é `true` com `status: ok` e prova completa da ação. Campos vazios são omitidos. `verified` aparece sempre.

| Saída | `status` | Significado |
| --- | --- | --- |
| 0 | `ok` | Ação concluída com a prova indicada em `reason` |
| 2 | `failed` | Pedido ou perfil inválido. Nada foi executado |
| 3 | `blocked` | Falta configuração, identidade, geração, requisito ou ação do operador |
| 4 | `failed` | Falha confirmada, sem efeito pendente |
| 5 | `uncertain` | Um efeito pode ter ocorrido sem resposta. Reconciliar com `lookup` ou `observe` antes de repetir |

## Configuração privada

Por omissão em `~/.config/fleet/hosts.json`, ou no caminho de `FLEET_HOST_CONFIG`. O ficheiro tem de pertencer ao utilizador, com modo 600, sem ligação simbólica e numa pasta sem escrita para outros. Ver o [exemplo fictício](hosts.example.json).

| Campo | Uso |
| --- | --- |
| `provider`, `target` | `local` com `target: "local"`, ou `ssh` com `utilizador@anfitrião`. O pedido tem de repetir o mesmo destino |
| `hostKey` | Chave pública do anfitrião, obrigatória em SSH. Obter pela consola da máquina, por exemplo `/etc/ssh/ssh_host_ed25519_key.pub`. Não usar `ssh-keyscan` sem comparar a impressão digital por outro canal |
| `sshPort`, `identityFile` | Opcionais. A chave pessoal fica no disco do operador e nunca é copiada |
| `hostname` | Nome curto esperado. No macOS aceita também o `LocalHostName` |
| `externalId`, `environmentId` | Opcionais. Depois de confirmar o resultado de `lookup`, fixar estes valores impede a troca silenciosa da máquina ou do T3 |
| `service` | Opcional. `{"manager": "systemd", "unit": …}` ou `{"manager": "launchd", "label": …}`. Sem este campo, `recover` não reinicia nada |

O SSH ignora `~/.ssh/config` e os `known_hosts` do utilizador. Cada chamada cria um `known_hosts` temporário só com a chave fixada e apaga-o no fim. Usa `StrictHostKeyChecking=yes`, `BatchMode`, sem reencaminhamentos, sem atualização de chaves e sem multiplexação. Um proxy, um salto ou um alias definido em `~/.ssh/config` não é usado.

## Ações

Todas as ações começam pela mesma [sonda](probe.sh), enviada por stdin para `sh -s`. A sonda lê o sistema, o nome, o ID da máquina e do arranque, o ID e o estado do T3, a revisão do Agent Home e os executáveis pedidos. O adaptador reduz a resposta aos campos do protocolo antes de a devolver.

| Ação | Exige | Efeito no destino | `ok` significa |
| --- | --- | --- | --- |
| `lookup` | — | Nenhum | Máquina identificada. `found` ou `adopted` |
| `adopt` | `externalId`, geração ≥ 1 | Escreve `~/.local/state/fleet/host-marker` se o conteúdo anterior for o esperado | Marcador com nome, geração e ID. Repetir a mesma geração não volta a escrever |
| `observe` | `environmentId`, `port`, geração | Nenhum | `ready`: identidade, geração, ID T3, porta, processo e HTTP 200 em `127.0.0.1` confirmados |
| `verify` | `environmentId`, `port`, `profile`, geração | Nenhum | `ready`: além de `observe`, sistema, revisão do Agent Home e executáveis obrigatórios |
| `bootstrap` | Os campos de `verify` | Pode correr o `apply` do Agent Home | Revisão aplicada e `verify` completo |
| `recover` | `environmentId`, `port`, geração | Pode reiniciar o serviço configurado | `healthy` sem ação, ou `restarted` com a mesma identidade e HTTP 200 |
| `wake` | — | Nenhum | `reachable`. Uma máquina desligada devolve `blocked/wake_unsupported` |
| `remove` | geração | Apaga apenas o marcador, se nome e geração coincidirem | `removed` ou `not_adopted`. A máquina, os projetos e o T3 ficam intactos |

**Geração.** O marcador no destino impede efeitos de pedidos antigos. Uma geração inferior à registada devolve `stale_generation`. Uma superior exige primeiro `adopt`. A escrita compara o conteúdo anterior, devolvendo `concurrent_change` se tiver mudado. Uma cópia do marcador noutra máquina devolve `marker_mismatch`.

**Bootstrap.** Só atua no Agent Home quando `agentHomeSync` é verdadeiro e a revisão difere. Chama o worker existente `~/.agents/fleet/tool.py`, que recusa um clone fora de `main`, com alterações locais, uma revisão diferente da publicada ou hooks por aprovar. Não clona o Agent Home, não instala ferramentas, não inicia o T3 e não autentica agentes. Cada falta devolve `blocked` com a razão.

**Recuperação.** Só reinicia o serviço nomeado na configuração do operador, e apenas se o ID T3 existente coincidir com o pedido. Nunca cria um ID T3 novo. O reinício preserva os dados em disco. Sem HTTP 200 em cerca de 30 s, devolve `failed/t3_not_ready`.

## O que `verified` não cobre

O adaptador não comprova a malha (`scope`, `peers`), a referência CPA, o transporte privado nem a associação ao Desktop. Valida apenas o seu formato. Estas provas pertencem à CLI, ao T3 e ao teste de [malha](../../docs/mesh.md). A CLI só pode anunciar `ready` depois de as combinar.

Uma ferramenta está presente quando o executável existe no `PATH` não interativo, alargado a `~/.local/bin`, `~/.bun/bin`, `~/.t3/bin`, `/opt/homebrew/bin` e `/usr/local/bin`. O adaptador não verifica versões, o daemon do Docker nem a autenticação dos agentes. O Xcode exige `xcode-select` a apontar para uma aplicação. O Chromium do macOS só é encontrado se estiver no `PATH`.

## Razões

| Grupo | Razões |
| --- | --- |
| Pedido | `invalid_request`, `invalid_profile`, `unsupported_tool`, `unsupported_agent` |
| Configuração | `not_configured`, `config_insecure`, `config_invalid`, `provider_mismatch`, `target_mismatch` |
| Transporte | `host_key_mismatch`, `ssh_auth_failed`, `unreachable`, `timeout`, `transport_unavailable`, `transport_lost`, `probe_failed`, `probe_incomplete`, `probe_invalid` |
| Identidade | `identity_unavailable`, `hostname_mismatch`, `identity_mismatch`, `environment_mismatch`, `t3_identity_missing`, `marker_invalid`, `marker_mismatch` |
| Associação | `not_adopted`, `adopted_elsewhere`, `stale_generation`, `generation_mismatch`, `concurrent_change`, `marker_path_unsafe`, `marker_write_failed`, `marker_unconfirmed` |
| Perfil | `os_mismatch`, `t3_unavailable`, `t3_port_mismatch`, `agent_home_missing`, `revision_mismatch`, `missing_tool`, `missing_agent` |
| Efeitos | `agent_home_blocked`, `agent_home_attention`, `agent_home_unconfirmed`, `recovery_unconfigured`, `restart_failed`, `restart_unconfirmed`, `t3_not_ready`, `wake_unsupported`, `internal_error` |

## Limites

- A primeira chave do anfitrião e o `hostname` dependem do operador. O adaptador não as descobre nem as aceita automaticamente.
- Um `uncertain` não é repetido pelo adaptador. A CLI deve reconciliar com `lookup` ou `observe` e só depois decidir.
- A exclusão entre pedidos depende da CLI com um único escritor. O marcador evita efeitos de gerações antigas, mas não substitui as reservas do coordenador.
- `remove` com o destino inacessível devolve `failed/unreachable`. O marcador antigo fica no destino e é substituído por um `adopt` posterior com geração superior.
- O worker do Agent Home identifica a máquina pelo nome do inventário. O nome Fleet tem de coincidir.

## Testes

Os testes simulam o destino e nunca abrem SSH nem executam a sonda. `sh -n` apenas valida a sintaxe do script.

```sh
cd adapters/host
python3 -B -m unittest discover -s tests -v
```
