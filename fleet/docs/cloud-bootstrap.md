# Arranque automático de uma VM Anthropic com `wired` · RC35

[Início](../README.md) · [Provisionamento](provision.md) · [Adaptador Anthropic](../adapters/anthropic/README.md#canal-privado-rc32) · [Verificador de integrações](../adapters/integrations/README.md) · RC31

**RC35 · Retoma pela CLI instalada.** A mesma VM chegou a `ready` após uma pausa do controlador de 25 min 01 s. O gestor confirmou a tarefa Git e o fecho retirou o nó pelo identificador.

**O ensaio RC34 na Anthropic chegou a `ready` em 4 min 06 s.** Com os [acessos preparados](#preparar-o-acesso), o [controlador RC34](../scripts/rc34_wired.py) validou os cinco requisitos na geração 1 e concluiu a tarefa Git, o fecho e o arquivo em 5 min 27 s. A autorização Work serve para consultar o catálogo. O T3 de laboratório usa um vínculo de leitura. O fornecedor não confirmou a libertação física da VM.

O RC34 prepara e conduz os controladores [RC32](../scripts/rc32_cloud.py), que abre o canal descrito abaixo, e [RC33](provision.md#da-política-à-primeira-tarefa--rc33), que executa a tarefa e o arquivo. No RC31 o operador fazia à mão o acesso à VM, o envio do par e o emparelhamento.

## Usar a CLI instalada · RC35

O RC35 inclui o controlador e os seus auxiliares na instalação. `fleet provision` exige que o executável pertença à distribuição indicada em `package`. Mantém o nome da variável do operador para compatibilidade. Não uses o binário de outra versão para retomar uma execução.

```sh
unset CPA_POOL_KEY
umask 077
export RC34_WIRED_POLICY=/caminho/absoluto/operator.json
fleet provision preflight
# Guardar um identificador por execução antes de a iniciar
RUN=$(python3 -B -c 'import secrets; print(secrets.token_hex(5))')
fleet provision run "$RUN"
fleet provision status "$RUN"
fleet provision job status "rc32-$RUN-job1"
fleet provision job logs "rc32-$RUN-job1"
```

O operador pode acrescentar `"inference": true` a `work` para pedir uma única resposta sintética ao Haiku 5.5 pelo CPA Work. O Mac fixa o modelo e o pedido. A VM recebe uma autorização por geração e nunca vê a chave do pool. Sem este campo, só se consulta o catálogo. A opção de topo `recoveryProbe` destina-se exclusivamente ao ensaio de interrupção. Por omissão ambas as opções estão desativadas.

O comando `fleet provision close "$RUN"` continua um fecho interrompido. A consulta de recibos concluídos funciona sem os ficheiros das credenciais temporárias. Mantém o ficheiro do operador, a instalação fixada e o estado local.

## Controlador do checkout · RC34

```sh
unset CPA_POOL_KEY
umask 077
export RC34_WIRED_POLICY=/caminho/absoluto/operator.json
RUN=$(openssl rand -hex 5)
python3 -B scripts/rc34_wired.py preflight      # todas as faltas de uma vez, sem VM
python3 -B scripts/rc34_wired.py run "$RUN"     # até ao arquivo, ou retoma
python3 -B scripts/rc34_wired.py status "$RUN"
python3 -B scripts/rc34_wired.py close "$RUN"   # repetível
```

`run` só cria a VM se todas as verificações passarem. Um resultado incerto é retomado até três vezes com os mesmos IDs, sem repetir mensagens, cliques ou envios. Depois fecha, mesmo que o percurso tenha falhado. Se o fecho ficar incerto, a execução fica aberta e `close` continua. Os códigos de saída são os do [RC33](provision.md#resultado).

`trial RUN HOOK` cria uma VM real com um emissor simulado. Serve para testar o resto do percurso e nunca chega a `ready`.

### Ficheiro do operador

Absoluto, fora do checkout e com modo `0600`. Indica os caminhos das credenciais, nunca os valores. `state` é uma pasta privada `0700` fora de repositórios.

```json
{
  "version": 1,
  "state": "/Users/…/lab/state",
  "package": {"path": "/Users/…/.local/opt/fleet/versions/0.2.0-rc35.1-darwin-arm64", "manifestSha256": "<64 hex>"},
  "anthropic": "/Users/…/lab/anthropic.json",
  "tailnet": {"tag": "tag:fleet-lab", "suffix": "tailXXXX.ts.net", "credential": "/Users/…/lab/oauth.json", "tagConfined": true},
  "tailscale": {"version": "1.106.6", "domains": ["pkgs.tailscale.com", "controlplane.tailscale.com"]},
  "work": {"host": "100.80.1.1", "key": "/Users/…/lab/work.key"},
  "controller": {"tailscale": {"path": "/usr/local/bin/tailscale", "sha256": "<64 hex>",
                               "target": {"path": "/Applications/Tailscale.app/Contents/MacOS/tailscale", "sha256": "<64 hex>"}},
                 "openssl": {"path": "/opt/homebrew/bin/openssl", "sha256": "<64 hex>"}},
  "desktop": {"runtime": {"path": "/Users/…/.t3/runtime/versions/0.1.17/t3", "sha256": "<64 hex>"}}
}
```

- `package` fixa a distribuição instalada. A CLI, os adaptadores e o verificador vêm daí, e cada ficheiro é comparado com o manifesto. Em `fleet provision`, o controlador e o hook de laboratório também pertencem à instalação verificada. Ao invocar diretamente o script RC34, estes dois componentes vêm do checkout.
- `tailscale.version` escolhe a versão oficial para a VM. O controlador confere o SHA-256 publicado e calcula os dos dois executáveis.
- `tagConfined` e `domains` são declarações do operador. O controlador não consegue ler a política do tailnet nem a rede do ambiente.
- `oauth.json` contém `clientId` e `clientSecret`. Em cada execução, o controlador pede um token de uma hora limitado à etiqueta e a dois âmbitos. O token e a credencial Work só ficam na pasta do hook enquanto o controlador trabalha.

### Preparar o acesso

A preparação dos acessos cabe ao operador. Na prova RC34, a política de isolamento ficou em vigor. O cliente OAuth e os dois domínios adicionais foram retirados no fim. Para repetir, confirmar novamente a política e preparar os acessos temporários antes de executar o comando.

1. **Etiqueta.** Declarar `tag:fleet-lab` em `tagOwners` e impedir que inicie ligações. Se a política tiver uma regra com origem `*`, a etiqueta fica incluída. Trocar essa origem pelas identidades atuais, por exemplo `autogroup:member` e as etiquetas permanentes, preserva o acesso existente e exclui a VM. O Mac precisa de chegar às portas 18881 e 19000 da etiqueta. Rever o efeito nos utilizadores convidados antes de guardar.
2. **Emissor.** Criar um cliente OAuth só com `auth_keys` e `devices:core` e com a única etiqueta `tag:fleet-lab`. É uma credencial duradoura. A documentação consultada não garante que `devices:core` só possa remover nós dessa etiqueta. Revogar o cliente depois do ensaio.
3. **Rede do ambiente.** Permitir `pkgs.tailscale.com`, `controlplane.tailscale.com` e os servidores DERP. Repor a lista no fim.
4. **CPA.** Guardar a credencial do intermediário Work num ficheiro `0600`. Não vai para a VM.

## Controlador RC32

### Percurso

| Passo | Efeito | Prova antes do efeito | Repetição |
| --- | --- | --- | --- |
| `plan` | Pasta do laboratório, política da CLI, configuração do verificador e `--dry-run` | Nome `rc32-<10 hex>`, nenhum outro laboratório RC32 aberto, configuração Anthropic do ambiente fixado | Recusa uma pasta existente |
| `create` | `fleet create anthropic --profile wired` | Planeamento sem obstáculos | Mesmo `requestId` na CLI |
| `key` | Uma mensagem fixa na sessão: a VM cria uma chave RSA-3072 de uso único em `/tmp/NOME` | A CLI está em `blocked/integrations`. A geração tem só `create`, `bootstrap` e `verify` concluídos. A VM confere a sessão, o arranque, o ambiente T3 e o servidor | Mesmo `requestId` no adaptador, sem reenvio |
| `package` | Pacote do par com um token aleatório, cujo SHA-256 fica fixado | Mesma geração | Local |
| `issue` | O hook do tailnet emite uma chave efémera, de uso único, pré-autorizada e com uma única etiqueta. O controlador cifra-a com o token para a chave da VM | Validade entre 5 minutos e `maxTtlSeconds`. Uma chave mais ampla é recusada e revogada no fecho | O hook devolve a mesma chave para os mesmos argumentos |
| `open` | Segunda mensagem: em segundo plano, a VM decifra, entra no tailnet em modo utilizador e abre o recetor | A VM volta a conferir a identidade e os SHA-256 do `tailscale` e do `tailscaled`, da imagem ou de uma versão oficial fixada. A chave e o ficheiro `authkey` são apagados logo após o uso | Mesmo `requestId`. Uma entrega duplicada não volta a correr |
| `node` | Revogação da chave já usada | Nome, chave do nó comunicada pela VM, etiqueta, endereço, MagicDNS, `whois` e plano de controlo coincidem | Leitura |
| `upload` | Um único `PUT /package` | O nó continua o mesmo. O pacote tem o SHA-256 fixado | **Nunca.** Uma resposta perdida fica `uncertain/upload_unconfirmed` |
| `link` | Emparelhamento de leitura num T3 isolado do Mac, `operation resume` e relé do catálogo | Identidade e estado inicial do par | **Nunca.** O código de emparelhamento é de uso único |

No fim, os cinco requisitos do recibo ficam `identity_verified`, `revision_applied`, `transport_verified`, `desktop_linked` e `cpa_grant_verified`, e a máquina fica `ready`. Tal como no RC31, o T3 isolado desfaz o vínculo e revoga a sessão OAuth antes de terminar.

Uma falha definitiva durante `run` aciona `close`. Uma falha incerta conserva o estado. Depois de o turno do Claude terminar, `run` retoma com os mesmos IDs. Se for preciso parar, usar `close`. Depois de iniciado o fecho, `run` devolve `closing`.

## Fecho

`close` regista cada parte e pode ser repetido. Uma parte já confirmada não volta a correr.

1. **Par.** Se o pacote foi enviado, espera pelo par e pede `/close` uma vez. Se o pacote não chegou, `DELETE /package` autenticado fecha o recetor. Sem resposta de nenhum dos dois, `uncertain/peer_unreachable`.
2. **Nó.** Espera que o nó efémero desapareça depois do logout. Se continuar listado, remove-o pelo hook. Só remove nós com a chave comunicada pela VM ou, se `open` ficou incerto, com o nome exato do laboratório, a etiqueta da política e o modo efémero.
3. **Credenciais.** Revoga a chave do tailnet e a autorização CPA da geração. Ambas as operações são idempotentes. Se `issue` ficou incerto, devolve `issue_unconfirmed` e a reconciliação fica com o dono do hook.
4. **VM.** Sem `open`, ou se o diário do adaptador provar que a mensagem não foi enviada, `discard` apaga a chave não usada. Caso contrário, `check` faz uma leitura e exige o marcador de fecho, as duas portas livres, a ausência de `~/.agents`, da autorização, do wrapper `tailscale` e de quaisquer ficheiros além dos marcadores. Cada nova leitura usa outro ID.

O diário guarda o identificador antes da cifragem, para permitir a revogação mesmo que a cifragem falhe. O fecho confirmado retira o token e o texto cifrado do diário. Se o fecho começar com o `open` sem prova, a chave é revogada primeiro e o adaptador não envia mais nada. Uma entrega posterior falha no `up` e limpa tudo. `destroy` exige o fecho completo e usa a CLI, como no RC31. O arquivo confirmado deixa a máquina em `cleanup_pending`. Uma resposta inconclusiva permanece `uncertain/archive_unconfirmed`. Continua sem haver confirmação do fornecedor de que a VM foi libertada.

## Política privada

`RC32_CLOUD_POLICY` indica um ficheiro absoluto, fora do checkout, com modo `0600`. Chaves desconhecidas são recusadas.

```json
{
  "version": 1,
  "anthropic": "/Users/…/lab/anthropic.json",
  "environment": "Fleet T3 Lab 7b118578",
  "channel": {"rpcPort": 18881, "catalogPort": 18913,
              "archive": {"url": "https://pkgs.tailscale.com/stable/tailscale_1.90.6_amd64.tgz", "sha256": "<64 hex>"},
              "tailscale": {"sha256": "<64 hex>"}, "tailscaled": {"sha256": "<64 hex>"}},
  "tailnet": {"hook": {"argv": ["/Users/…/hooks/tailnet"], "sha256": "<64 hex>"},
              "tag": "tag:fleet-lab", "suffix": "tailXXXX.ts.net", "maxTtlSeconds": 900},
  "cpa": {"hook": {"argv": ["/Users/…/hooks/cpa"], "sha256": "<64 hex>"},
          "pool": "work", "model": "claude-haiku-5-5", "maxCatalog": 3},
  "controller": {"tailscale": {"path": "/usr/local/bin/tailscale", "sha256": "<64 hex>"},
                 "openssl": {"path": "/opt/homebrew/bin/openssl", "sha256": "<64 hex>"}},
  "desktop": {"runtime": {"path": "/Users/…/.t3/runtime/versions/0.1.17/t3", "sha256": "<64 hex>"}}
}
```

`channel` é copiado para o destino `default` da configuração Anthropic do laboratório. Sem `archive`, `tailscale` e `tailscaled` levam também `path`, com caminhos absolutos na imagem. O URL só aceita versões estáticas oficiais em `pkgs.tailscale.com`. Com o [par RC32](../tests/cloud/rc32/cloud/vm.py), as portas são 18881 e 18913. Em `controller.tailscale`, `target` fixa o programa que um script de arranque executa. Os hooks têm de pertencer ao utilizador e não podem ser alterados por outros. Antes de cada chamada, o controlador verifica o SHA-256.

## Contratos dos hooks

Cada hook escreve uma única linha JSON e termina com código 0. O código 3 indica recusa. O código 5, um sinal ou um tempo de espera excedido deixam o resultado incerto. Os restantes códigos de erro indicam falha. Uma emissão sem identificador válido exige reconciliação. O ambiente tem só `PATH`, `HOME` e `LANG`.

**Tailnet.** Fica no Mac, com credenciais próprias do plano de controlo. Não as entrega à VM.

| Chamada | Resposta |
| --- | --- |
| `issue NOME GERAÇÃO EXTERNALID` | `{"version":1,"keyId","key":"tskey-auth-…","expiresAt","tags":[TAG],"ephemeral":true,"reusable":false,"preauthorized":true}`. Os mesmos argumentos devolvem a mesma chave enquanto for válida e não tiver sido usada. Caso contrário, código 3 |
| `revoke KEYID` | `{"version":1,"keyId","revoked":true}`, também quando a chave já não existe |
| `nodes NOME` | `{"version":1,"nodes":[{"id","name","nodeKey","tags","ephemeral"}]}`. Só leitura. `id` é o StableID |
| `remove NODEID` | `{"version":1,"nodeId","removed":true}`, também quando o nó já não existe |

**CPA.** O verificador chama `issue NOME GERAÇÃO ENVIRONMENTID POOL` com o [contrato existente](../adapters/integrations/README.md#cpa-por-autorização-limitada).

| Chamada | Resposta |
| --- | --- |
| `catalog POOL SHA256` | `{"version":1,"http":200,"models":[…]}`, ou 401 ou 403. Recebe apenas a impressão da autorização. O hook valida a autorização emitida antes de consultar o catálogo |
| `infer POOL SHA256 DESAFIO` | Opcional no RC35. Uma resposta exata do modelo fixado, para um único desafio por execução. Uma intenção sem resposta bloqueia novo envio |
| `revoke NOME GERAÇÃO ENVIRONMENTID POOL` | `{"version":1,"revoked":true}`, também quando não existe |

O [adaptador de laboratório](../adapters/lab/README.md) implementa os dois contratos. Mantém a credencial Work no controlador. Por omissão só permite a leitura do catálogo. O operador pode autorizar também a prova de inferência. A revogação retira apenas a autorização de laboratório. Os testes usam respostas simuladas. O RC34 cria a pasta do hook em cada execução. A gestão de chaves no CPA real pelo [emissor partilhado](../adapters/issuer/README.md) continua por provar.

## Garantias e limites

- **Credenciais na VM.** A VM não recebe a chave do pool nem credenciais pessoais. Recebe uma chave Tailscale de uso único, já revogada depois de entrar, uma autorização CPA limitada à geração e o token do laboratório. No Claude, a chave e o token só passam cifrados para a chave de uso único da VM. O código de emparelhamento passa apenas pelo tailnet.
- **Comandos.** O texto que corre na VM é do adaptador e está fechado. O pedido só escolhe a fase e envia o texto cifrado e o SHA-256 do pacote. O par aceita apenas operações predefinidas com argumentos limitados. A prova de inferência só é admitida depois da verificação das cinco integrações.
- **Identidade.** A sessão, o arranque, o ambiente T3 e o servidor são conferidos na VM em cada fase. A chave do nó comunicada pela VM tem de coincidir com o tailnet visto do Mac e com o plano de controlo antes de qualquer envio.
- **Sem reenvio.** As mensagens ao Claude usam o diário do adaptador. Uma prova em falta bloqueia mensagens novas e a mesma fase retoma sem reenviar. O envio do pacote e o emparelhamento ficam registados antes do efeito.
- **Âmbito.** Um laboratório RC32 de cada vez. O fluxo não usa o inventário ativo, os T3 pessoais nem serviços permanentes. O vínculo é feito num T3 isolado e só de leitura.

## Limites da prova real

O RC34 confirmou o arranque em modo utilizador, a resolução MagicDNS no Mac, o acesso às portas 18881 e 19000, a transferência do pacote, o vínculo T3 e a revogação dos acessos da geração.

- No RC34 o nó saiu por logout. O RC35 atrasou o logout e confirmou a remoção do nó ainda listado, antes de terminar o prazo de 12 segundos. O caso de um nó já offline continua por verificar.
- O processo de fundo da VM manteve-se disponível durante o corte do controlador. O ensaio preservou o disco do Mac e o processo da VM. Ainda falta repetir o percurso com perda de um destes dois recursos.
- A [tarefa Git](provision.md) do RC34 usou o adaptador diretamente. O RC35 registou a tarefa no gestor e conservou o recibo no estado privado. No RC35 a interrupção ocorreu antes da tarefa. O RC36 confirmou a retoma depois da entrega e antes de receber a resposta, com os diários preservados.

## Usar só o RC32

```sh
unset CPA_POOL_KEY
umask 077
export RC32_CLOUD_POLICY=/caminho/absoluto/policy.json
python3 -B scripts/rc32_cloud.py rc32-$(openssl rand -hex 5) "$FLEET" plan
python3 -B scripts/rc32_cloud.py NOME "$FLEET" run       # até ready, ou retoma
python3 -B scripts/rc32_cloud.py NOME "$FLEET" status    # resumo sem segredos
python3 -B scripts/rc32_cloud.py NOME "$FLEET" close     # repetível
python3 -B scripts/rc32_cloud.py NOME "$FLEET" destroy
```

O código de saída é 3 para `blocked` e 5 para `failed` ou `uncertain`. O resultado é uma única linha JSON com `status` e `reason`, sem argumentos de subprocessos. O controlador obtém o bloqueio comum `~/.local/state/fleet/rc32.lock` antes de ler o diário em `~/.local/state/fleet/NOME`. Volta a verificar a existência de outro laboratório ativo antes de criar a VM.
