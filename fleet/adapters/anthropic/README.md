# Adaptador Anthropic · `fleet-anthropic`

**Piloto real assistido.** O adaptador cria e gere sessões descartáveis do Claude Code on the web através do Mac Chrome, no perfil configurado do operador. Não usa segredos, não aprova pedidos de permissão do Claude e não substitui a VM. Está isolado do laboratório em `tests/anthropic_cloud`: não importa esse código nem lê `runs/`.

**Sem Chrome.** Um destino com `cli` usa o Claude Code oficial. Cobre a criação em ambientes próprios `ccpool_`, a criação de sessões alojadas por uma rotina ou por uma pessoa, a entrega assinada dos seus resultados e a continuação de sessões existentes. Nos ambientes `ccpool_`, o próprio computador pode criar, cancelar e comprovar a libertação das máquinas. `fleet-anthropic-cli` com argumentos serve o operador. Ver o [guia](../../docs/anthropic-cli.md).

**Sondas opcionais da RC90**. Só no laboratório, com `cli.delivery.presence` igual a `true` e o mesmo recetor atualizado, o turno de `verify` lança também um diagnóstico de até 15 minutos. Cada `observe` exige uma resposta a um desafio novo antes de devolver `verified`, `probeId` e `expiresAt`. O gestor exige a capacidade explícita `warm-presence-v1`. O envio de trabalho novo volta a verificar o T3. Sem resposta, `observe_unavailable` impede o envio. A opção está desligada por defeito. O resto desta página descreve o percurso do Chrome.

O coordenador Go chama o executável uma vez por operação. Lê um pedido JSON no stdin e escreve uma única resposta JSON no stdout. Termina com código 0 sempre que escreve uma resposta. Sem resposta, por exemplo se o `uv` não conseguir resolver o SDK MCP, o coordenador deve tratar a operação como não executada.

```sh
echo '{"version":1,"action":"lookup","requestId":"r1","name":"anth-1","generation":1,"provider":"anthropic"}' \
  | adapters/anthropic/fleet-anthropic
```

## Primeira tarefa de computação

No RC28, o mesmo executável também aceita o protocolo de computação para uma tarefa fixa. A opção `"firstTask": "git-roundtrip-v1"` no destino exige a imagem fixada. A política do gestor tem de fixar o adaptador em `workloads.compute` com `receipt-v1` e autorizar `compute` para a identidade exata em `workloads.targets`. O pedido só aceita `["git-roundtrip-v1"]`.

A VM confere a sessão, o arranque, o selo, a imagem, o ambiente T3 e o HTTP. Grava uma marca exclusiva por recibo, cria um repositório temporário sem modelo, escreve um objeto Git e relê o conteúdo. O controlador compara o SHA-256 com o esperado para o recibo, o ambiente e o arranque. A consulta de um resultado pendente nunca envia uma mensagem. O diário permite consultar o resultado confirmado sem outro turno. O modelo vê o desafio e pode calcular a resposta. Esta prova depende da confiança na sessão.

A opção `"firstTask": "bun-test-v1"` corre os testes de um projeto Bun local aprovado por resumo. Exige `image` e `bunProject` com `path` e `sha256`. O pedido só aceita `["bun", "test", "sha256:<64 hex>"]`. Cada destino aceita uma das duas tarefas. O [guia do Bun](../../docs/cloud-bun.md) descreve as regras do projeto, os resultados e os limites.

## Requisitos

- `uv` e Python ≥ 3.11. O `uv` instala o SDK `mcp==1.30.0` num ambiente isolado.
- `~/.local/bin/mac-chrome-mcp` com o relé do Mac ligado e o perfil configurado autenticado na conta do operador.
- Um ambiente cloud no Claude Code com Linux, `python3`, `t3` no `PATH` e as ferramentas exigidas pelo perfil. O adaptador verifica-as, mas não as instala.
- A interface do Claude e do Chrome em inglês, como no laboratório.

## Configuração privada

O ficheiro fica em `~/.config/fleet/anthropic.json`, ou no caminho de `FLEET_ANTHROPIC_CONFIG`. Tem de estar dentro do HOME, fora deste checkout, pertencer ao utilizador e não permitir escrita a outros. O diário fica em `~/.local/state/fleet/anthropic`, com pastas `0700` e ficheiros `0600`. Sem configuração válida, todas as ações devolvem `blocked`.

```json
{
  "version": 1,
  "mac": "mac",
  "chromeProfile": "Main",
  "t3Version": "0.1.16",
  "targets": {
    "default": {
      "operatorAccount": "Nome", "environment": "Fleet Anthropic", "model": "Haiku 5.5",
      "image": {"fleetPath": "/usr/local/bin/fleet", "fleetSha256": "<64 hex>", "profileDigest": "sha256:<64 hex>"}
    }
  }
}
```

`operatorAccount` é o início do nome visível no botão da conta no Claude. `environment` é o nome do ambiente cloud. O campo `target` do pedido escolhe a entrada, por omissão `default`. Os rótulos não aceitam aspas. Campos desconhecidos são recusados. `macChromeMcp`, `stateDir`, `image` e [`cli`](../../docs/anthropic-cli.md#configurar) são opcionais.

`image` identifica a [CLI na imagem](../../scripts/images/README.md) pelo caminho absoluto, pelo SHA-256 do executável e pelo resumo do perfil `default`. Em cada `bootstrap`, `verify` e `recover` a VM confirma o ficheiro regular executável, o SHA-256 e a saída de `fleet profile show default --json` com `version` 1 e `status` `ok`, antes de verificar o T3. O serviço T3 não arranca se a imagem não coincidir.

Para a variante de compilação no primeiro arranque, acrescenta a `image` os campos `launcherSha256` e `installerSha256` de `scripts.anthropic` do manifesto gerado por `first_use.py`. Só se aplicam a `/usr/local/bin/fleet`. O arranque valida os dois ficheiros antes de executar o lançador, serializa a compilação local e exige o binário e o perfil originais no fim. Sem os dois campos, apenas o executável final é aceite.

## Protocolo

Pedido: `version`, `action`, `requestId`, `name`, `generation`, `provider` (`anthropic`), `target`, `externalId`, `environmentId`, `profile` e `port`. Chaves desconhecidas, tipos errados ou valores fora dos padrões dão `failed` com `invalid_request` ou `invalid_profile`.

Resposta: `version`, `status` (`ok`, `blocked`, `failed` ou `uncertain`) e `reason` em snake_case curto. Quando conhecidos, inclui `externalId`, `environmentId` e `bootId`. Inclui `verified: true` apenas num `verify` com sucesso, juntamente com `externalId` e `environmentId`. As respostas nunca contêm URLs, IDs de sessão, conteúdos da página ou texto livre.

- `externalId` tem o formato `ant-` seguido de 32 hexadecimais. Deriva do SHA-256 do ID da sessão remota, o mesmo valor que a VM obtém de `CLAUDE_CODE_REMOTE_SESSION_ID`. O URL da sessão fica só no diário privado.
- `bootId` é o `boot_id` do Linux. Uma mudança indica um novo arranque da VM.
- `environmentId` é o ID do ambiente do servidor T3 na VM.

O perfil só aceita os campos resolvidos `tools`, `agents`, `revision`, `agentHomeSync`, `server`, `desktop`, `scope`, `peers`, `cpa`, `transport` e `os`, no formato enviado por `wire()` em `internal/control/driver.go`. `agentHomeSync` e `revision` são aceites mas não aplicados nem comprovados: pertencem ao adaptador de integrações do coordenador. Os mapas `tools` e `agents` associam nomes simples a `required` ou `optional`. Cada nome corresponde a um binário fixo no adaptador, por exemplo `python` → `python3`. Um perfil não consegue introduzir comandos, caminhos ou argumentos na VM.

## Ações

| Ação | Efeito | Resultado `ok` |
| --- | --- | --- |
| `preflight` | Sem efeitos. Confirma a configuração, o destino, o perfil, o projeto Bun aprovado, a geração no diário e o estado do relé do Chrome. Não abre separadores nem consome turnos. | `preflight_ready`. Uma geração já criada dá `failed` `generation_exists`. Um envio sem prova dá `blocked` `create_unconfirmed`. |
| `create` | Abre um separador próprio no perfil, confirma a conta e o destino cloud através de **Runs on Cloud** ou do submenu **Environments**, seleciona ambiente e modelo e envia um pedido fixo de identidade. Repõe depois os seletores do operador e fecha o separador. | `created` com `externalId` e `bootId`, ou `identity_pending` com `externalId` se a VM ainda não respondeu. |
| `lookup` | Só lê o diário local. Não abre o browser. | `known` ou `archived`, com os identificadores guardados. |
| `observe` | Lê a página da sessão sem enviar mensagens. | `idle`, `busy`, `permission_required` ou `archived`, com o último `bootId` visível. |
| `bootstrap` | Inicia `t3 serve` em `127.0.0.1:<port>` como tarefa de fundo do Claude, com estado em `~/.local/share/fleet/<name>-g<generation>`, e verifica ferramentas, imagem, versão do T3, selo, HTTP e ambiente. | `bootstrapped` com `environmentId`. Não marca a máquina como verificada. |
| `verify` | Volta a comprovar identidade da sessão, arranque, ferramentas exigidas, imagem, versão do T3, selo, processo, posse da porta HTTP local e o mesmo `environmentId`. | `verified` com `verified: true`. |
| `wake` | Envia um pedido fixo de identidade, que retoma uma sessão inativa. | `awake` ou `rebooted` se o `bootId` mudou. |
| `recover` | Reinicia apenas o servidor T3 da mesma sessão sobre o estado preservado, depois de confirmar a sessão, o selo e o ambiente. | `recovered`. Sem estado devolve `failed` `state_lost`. Com outro selo devolve `failed` `state_conflict` e não arranca o T3. |
| `channel` | Só para o [controlador RC32](../../docs/cloud-bootstrap.md). Envia uma fase fixa do [canal privado](#canal-privado-rc32) depois de conferir a identidade no diário. | `channel_key_ready`, `channel_opened`, `channel_discarded` ou `channel_closed`. |
| `destroy` | Para o servidor T3, confirma que o processo terminou e a porta fechou, apaga a pasta da geração na VM e arquiva a sessão na lista do Claude. | `archived`, sem `verified`. O arquivo não comprova a destruição da VM nem o fim da faturação. O coordenador fica em `cleanup_pending` até à confirmação do operador. |

A imagem deve fornecer `t3` no PATH ou em `/opt/t3-mesh/t3`. O primeiro `bootstrap` de cada geração grava na pasta de estado um selo aleatório, guardado também no diário. `verify` e `recover` exigem o mesmo selo, o que comprova que a pasta sobreviveu, por exemplo após um novo `bootId`. A paragem devolve `stop_failed` se o processo ou a porta continuarem ativos e `cleanup_failed` se a pasta não desaparecer. O serviço usa um diretório próprio e um ambiente de processo limitado. Após uma tentativa de arquivo sem confirmação, `check_archive` só lê a página original e exige o estado arquivado e o botão de desarquivar. O diário deve comprovar a paragem quando houve configuração do serviço.

Na RC74, o início de um pedido de `wake`, `recover` ou `verify` suspende a admissão de trabalho até à próxima verificação bem-sucedida. A recuperação depende da política do coordenador. O adaptador devolve `service_unverified` para um trabalho novo durante esta suspensão e `probe_superseded` se alguém tentar usar uma verificação anterior como prova atual. O histórico mantém a decisão original.

## Envio único e sessões simultâneas

Cada ação mutável grava a intenção antes do primeiro efeito. Com o mesmo `requestId` e os mesmos argumentos, devolve o resultado guardado ou retoma a espera pela prova original sem reenviar. Argumentos diferentes dão `request_mismatch`. Se o clique de envio aconteceu e não há prova, a resposta é `uncertain`. Nesse caso o adaptador recusa reenviar e criar outra sessão na mesma geração, e `lookup` mantém `create_unconfirmed`. A reconciliação fica a cargo do operador ou de um novo `requestId` depois de verificar a sessão.

Antes de enviar uma mensagem nova, o adaptador procura na página a prova de cada mensagem anterior da geração que foi, ou pode ter sido, enviada sem prova. Pode expandir saídas de comandos terminados, como na espera normal. Uma prova encontrada fecha essa mensagem. Sem prova devolve `blocked` com `permission_required`, `session_busy` ou `previous_unconfirmed` e não envia nada. A mensagem anterior retoma com o seu próprio `requestId`. Se nunca chegou à sessão, o adaptador não o consegue provar e a reconciliação é manual.

Só um processo usa o Chrome do operador de cada vez. Os outros esperam até `queue` segundos e devolvem `blocked` `browser_busy` sem qualquer efeito. Cada ação termina antes de `budget` segundos, abaixo do limite de seis minutos do coordenador. Um turno mais longo devolve `uncertain` `result_pending`, que retoma sem reenvio. O diário de cada máquina tem o seu próprio bloqueio. Pedidos simultâneos à mesma máquina devolvem `machine_busy`.

Uma sessão nova só fica associada à máquina se a página mostrar o marcador deste pedido. Cada sessão e cada `environmentId` ficam reservados para uma única máquina e geração em `<stateDir>/claims`, mesmo após o arquivo. Uma mensagem que chegue à sessão de outra máquina dá `uncertain` `session_crossed`. Um ambiente T3 já usado por outra máquina dá `failed` `environment_reused`. Em ambos os casos não há reenvio.

As provas são linhas `FLEET_<KIND> <marcador> <sha256 da sessão> <boot_id> <ambiente> <código>` impressas pelo script fixo do adaptador. O marcador é aleatório por operação. O adaptador compara o resumo da sessão com o guardado no `create`.

## Capacidades e bloqueios

| Requisito do perfil | Estado | Resposta |
| --- | --- | --- |
| `os` vazio ou `linux` | Automático | Outro valor: `blocked` `unsupported_os`. |
| `tools` e `agents` da tabela fixa | Verificação automática da presença | Nome exigido desconhecido: `blocked` `unsupported_tool` ou `unsupported_agent`. Binário ausente: `blocked` `missing_<nome>`. A autenticação dos agentes não é verificada. |
| `server` | Automático, sempre exigido | T3 ausente ou versão diferente da configurada: `blocked`. |
| `agentHomeSync`, `revision` | Fora deste adaptador | Aceites sem efeito. O coordenador bloqueia a sincronização na Anthropic ou trata-a noutro adaptador. |
| `cpa` | Não suportado | `blocked` `cpa_unsupported`. |
| `transport` | Não suportado | `blocked` `transport_unsupported`. O servidor só escuta em localhost. |
| `desktop: required` | Não suportado | `blocked` `desktop_unsupported`. `optional` é ignorado. |
| `peers`, `scope` | Não suportado | `blocked` `mesh_unsupported`. |

Estes bloqueios acontecem antes de criar ou enviar qualquer coisa. Se o coordenador tratar transporte, Desktop ou malha por conta própria, deve retirar esses campos do perfil enviado ao adaptador.

Bloqueios da imagem: `fleet_missing`, `fleet_mismatch` e `fleet_profile_mismatch`.

Outros bloqueios: `config_*`, `target_unknown`, `chrome_unavailable`, `chrome_profile_unavailable`, `browser_busy` e `machine_busy` (outro processo em curso), `operator_mismatch`, `cloud_runner_unavailable`, `selection_unconfirmed`, `draft_pending`, `session_busy`, `previous_unconfirmed`, `ui_unexpected`, `tab_changed`, `permission_required` e `session_not_listed`. Perante um pedido de autorização na sessão, o adaptador espera até ao prazo e devolve `blocked` sem aprovar. Depois de o operador decidir, repetir o mesmo `requestId` retoma a espera.

## Canal privado (RC32)

A ação `channel` não é enviada pelo coordenador Go. Só o [controlador RC32](../../docs/cloud-bootstrap.md) a usa, com o mesmo executável fixado. O pedido normal leva também `channel` com `stage` (`key`, `open`, `discard` ou `check`). Na fase `open`, `cipher` tem 512 caracteres base64 e `digest` é um SHA-256 com 64 hexadecimais. Fora de `channel`, `channel` é recusado com `invalid_request`. `externalId`, `environmentId` e `port` têm de coincidir com o diário. O adaptador envia à VM a sessão, o arranque e o ambiente do próprio diário, e a VM confere-os antes de qualquer efeito.

O destino precisa de `channel` na configuração privada: `rpcPort`, `catalogPort`, `tailscale` e `tailscaled`. Sem `archive`, cada binário tem `path` e `sha256`. Com `archive` (`url` de `pkgs.tailscale.com/stable`, `sha256`), têm só `sha256`. Sem esta chave, a ação devolve `blocked` `channel_unconfigured`.

| Fase | Na VM | Resposta `ok` |
| --- | --- | --- |
| `key` | Cria `/tmp/NOME` com `0700` e uma chave RSA-3072 de uso único. Uma entrega duplicada mostra a mesma chave | `channel_key_ready` com `publicKey` |
| `open` | Em segundo plano: confere e copia os binários, decifra `{"a": chave Tailscale, "t": token}`, apaga a chave, entra em modo utilizador com `--state=mem:` e aceita um único `PUT /package` com o SHA-256 pedido. Corre o pacote e, no fim ou após falha, faz logout, termina os processos e apaga tudo menos os marcadores | `channel_opened` com `nodeKey` e `address` |
| `discard` | Apaga uma chave que não foi aberta | `channel_discarded` |
| `check` | Só leitura: fecho marcado, portas livres e sem Agent Home, autorização, wrapper ou ficheiros residuais | `channel_closed` |

As linhas `FLEET_CHANNELKEY` e `FLEET_CHANNELNODE` acompanham a prova `FLEET_CHANNEL` e levam o mesmo marcador. A chave pública inclui o seu SHA-256, e uma cópia com erros dá `channel_key_garbled`. `channel_pending` dá `uncertain`. Também podem surgir `openssl_missing`, `tailscale_missing`, `archive_unavailable` (`blocked`), `tailscale_mismatch`, `archive_mismatch`, `cipher_invalid`, `tailscale_up_failed`, `node_unexpected`, `channel_used`, `channel_open`, `ports_busy`, `residue` (`failed`) e `identity_mismatch`. A mensagem de `open` indica ao modelo que o comando abre uma ligação privada temporária. As restantes mantêm a regra de não usar rede fora de localhost.

## Imagem e limite semanal no Chrome

Se o submenu carregar sem a imagem configurada, o adaptador devolve `blocked/environment_not_listed`. Confirma a imagem do laboratório antes de iniciar outra geração. O adaptador nunca escolhe uma substituta por conta própria.

Na interface portuguesa, o indicador semanal de todos os modelos a 100%, a mensagem de limite atingido e o botão de compra em conjunto dão `blocked/weekly_limit_reached` antes do envio. Uma mensagem antiga isolada não basta. Depois do clique, sem recibo, a espera devolve `uncertain/weekly_limit_reached`. Se a criação já identificou a sessão, pode devolver `identity_pending`. Não repitas o envio. Se o primeiro arranque foi bloqueado antes do clique, o arquivo dispensa o turno de paragem. A RC58 documenta o caso real.

## Limites

- Toda a condução depende do Mac, do relé Mac Chrome, do perfil autenticado e dos rótulos atuais da interface. Uma alteração na interface dá `ui_unexpected` antes do envio, ou `uncertain` depois.
- O servidor T3 corre como tarefa de fundo da sessão do Claude e está sujeito aos limites da plataforma. Não há transporte privado, emparelhamento do Desktop nem ligação a outros ambientes. A exceção é o [canal privado](#canal-privado-rc32) que o controlador RC32 abre e fecha, e que fica fora do coordenador Go.
- `observe` lê apenas o que a página mostra. Não deteta a perda da VM nem confirma o estado do T3 sem um novo turno.
- O `bootId` e o código de cada prova vêm do texto devolvido pelo modelo. O marcador e o resumo da sessão reduzem a confusão com respostas antigas, mas não autenticam criptograficamente a VM.
- Cada `create`, `bootstrap`, `verify`, `wake`, `recover` e `destroy` consome um turno na conta Anthropic.
- O arquivo remove a sessão da lista. Não há prova de destruição pelo fornecedor nem de libertação física.
- As duas sessões simultâneas partilham o Chrome em série. O bloqueio é por `stateDir` e o adaptador OpenAI não o usa. Para sessões Anthropic e Codex em paralelo, o coordenador deve serializar as chamadas.
- `observe` não devolve `verified`. No coordenador atual, `health` numa máquina Anthropic termina em `failed` com o estado lido, por exemplo `idle`.
- A verificação da imagem confirma o executável e o perfil embutido. Não verifica adaptadores, Agent Home nem credenciais.

## Testes

Na pasta do adaptador, `python3 -B -m unittest discover -s tests`. Os testes usam uma simulação do Claude e do Chrome e executam o script da VM localmente sem rede. Não abrem o browser nem contactam a Anthropic. `test_robustness.py` cobre a imagem, o selo, cliques perdidos, provas tardias, o prazo, dois processos em simultâneo, o Chrome ocupado, sessões e ambientes cruzados e o formato de `wire()`. `test_guest.py` executa o script real da VM num HOME temporário. `test_bun.py` cobre as regras do projeto e o trabalho `bun-test-v1`. `test_claude_code.py` lança um executável `claude` simulado e cobre o percurso sem Chrome. As provas com Bun real ficam fora desta pasta. `test_channel.py` executa o texto real do canal com `openssl` e um par Tailscale simulado, e depois a ação através do Claude simulado. Na raiz, `python3 -B scripts/smoke_cloud.py` verifica o contrato com a CLI.
