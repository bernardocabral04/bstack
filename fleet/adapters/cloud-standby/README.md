# Reserva cloud do Fleet · `cloud-standby`

[Protocolo de proteção](../../internal/control/protect.go) · [Adaptador de referência Firecracker](../standby/README.md) · [Operação](../../docs/operations.md#proteção-automática-da-reserva)

**Implementado e testado só offline.** Ainda não foi validado com a Anthropic, a OpenAI, o Tailscale ou uma VM real. O adaptador liga o observador do Fleet a uma sessão cloud nova, criada pelo [`fleet-anthropic`](../anthropic/README.md) ou pelo [`fleet-openai`](../openai/README.md). Cada etapa fica num recibo durável antes do primeiro efeito. Cada ligação volta a confirmar o nó Tailscale, a chave TLS e o arranque Linux da VM.

## Componentes

| Executável | Onde corre | Quem o chama | Função |
| --- | --- | --- | --- |
| `provision` | Reserva promovida B | Fleet, por `protection.path` | Cria, configura e ativa a sessão C |
| `copy` | Reserva promovida B | Fleet, por `protection.next.path` | Encaminha `fleet replica-io` para C pelo canal verificado |
| `guest` | Sessão nova C | Ambiente cloud do operador | Aplica o modelo local, ativa o observador e responde à réplica |

Os três ficheiros são iguais e o nome do ficheiro escolhe a função. O Fleet fixa o SHA-256 do executável. Antes de importar o pacote `fleet_cloud_standby/`, o executável compara o resumo do pacote com o campo `package` do ficheiro privado do operador. Um resumo diferente termina com código 3 sem executar código do pacote. A dependência é a biblioteca padrão do Python ≥ 3.9. O `/usr/bin/python3` do macOS serve.

## Contrato com o Fleet

O pedido e a resposta são exatamente os de `provisionRequest` e `provisionReply`, descritos no [adaptador de referência](../standby/README.md#contrato-de-aprovisionamento). O adaptador recusa campos a mais, chaves repetidas, tipos errados, `requestId` fora de 24 hexadecimais e campos de etapa em falta ou em excesso.

A resposta de sucesso tem `version`, `status: "ok"`, `stage`, `requestId`, `manager`, `pair` e `bootId`. Só a ativação acrescenta `digest` e `watching: true`. Em qualquer outro caso o stdout fica vazio. O código de saída é 5 para um resultado incerto e 3 para um bloqueio ou falha. O Fleet trata ambos como `uncertain` e mantém a fila parada. O motivo fica em `lastError` no recibo e no stderr, que o Fleet descarta.

| Etapa | O adaptador só responde `ok` depois de |
| --- | --- |
| `create` | O adaptador do fornecedor confirmar a sessão. Uma leitura sem envio obtém o arranque Linux: `observe` na Anthropic, `bootstrap` na OpenAI. Tem de existir um só nó online com o nome e as etiquetas configuradas. O WhoIs tem de confirmar o StableID desse nó. A VM C tem de responder por mTLS com o mesmo arranque e, na Anthropic, com o mesmo resumo da sessão. |
| `configure` | Repetir as provas de identidade. C confirma o modelo local para o gestor, o par e o prazo. Recusa uma base ou política existente, grava a política uma vez e valida-a com `fleet providers --json`. |
| `activate` | Repetir as provas de identidade. C confirma o resumo, a época, a revisão 1, o par, o gestor, `site: reserve` e a ausência de promoção. Inicia `fleet daemon watch --json --notify-ready` uma vez e lê `fleet-watch-ready` como primeira linha do stderr. |
| `lookup` | Retomar a etapa original com os mesmos identificadores. Nunca usa um novo pedido ao fornecedor nem relança o observador. |

O `bootId` devolvido ao Fleet é `SHA-256(JSON canónico de {v, provider, externalId, boot, node, pin})`. Inclui a sessão do fornecedor, o `boot_id` Linux, o StableID do nó e o SHA-256 do certificado de C. Qualquer troca muda o valor e a chamada falha.

## Recibos e reconciliação

Os recibos ficam em `~/.local/state/fleet/cloud-standby/receipts/`, um ficheiro `0600` por plano, numa pasta `0700`. A escrita usa um ficheiro temporário, `fsync`, mudança de nome e `fsync` da pasta. Um bloqueio `flock` serializa as chamadas do mesmo plano.

| Situação | Comportamento |
| --- | --- |
| `create` com outro `requestId` depois do primeiro | `plan_already_used`. Um plano cria no máximo uma sessão. |
| O fornecedor bloqueou antes de enviar, por exemplo `chrome_unavailable` | Mantém a intenção. A consulta repete o mesmo `requestId` do fornecedor, que o seu diário deduplica. |
| A resposta do fornecedor perdeu-se ou veio incerta | Fica `provider_uncertain`. A consulta usa só o `lookup` do fornecedor, que lê o diário local. Nunca reenvia `create`. |
| O fornecedor falhou | Fica `provider_failed` e exige o operador. |
| O nó ainda não apareceu | Espera até `bindSeconds` e devolve `node_absent` como incerto. A consulta seguinte continua. |
| O arranque, a sessão, o nó ou o certificado mudaram | Falha sem gravar a ligação e sem contactar C para configurar. |
| A resposta de C perdeu-se | O mesmo pedido volta a C. C regista cada etapa antes do efeito e devolve o resultado guardado para o pedido idêntico. |
| C terminou durante a ativação, antes de registar o PID | `activation_unconfirmed`. C não arranca um segundo observador. |
| O observador parou | `observer_stopped`, definitivo. Não há relançamento. |
| O observador ainda não emitiu o sinal | `observer_not_ready`, incerto. A consulta volta a ler o sinal. |

## Ficheiro privado em B

Fica em `~/.config/fleet/cloud-standby.json`, porque o Fleet só passa `HOME`, `PATH=/usr/bin:/bin` e `LANG`. O ficheiro e os ficheiros de identidade têm de ter dono igual ao utilizador e modo `0600` no máximo, numa pasta `0700`, fora de qualquer checkout Git e sem ligações simbólicas. Campos desconhecidos são recusados.

```json
{
  "version": 1,
  "package": "<adapters/cloud-standby/provision --package-digest>",
  "tailscale": {"path": "/usr/local/bin/tailscale", "sha256": "<shasum -a 256>"},
  "identity": {"certificate": "/home/op/.config/fleet/cloud-standby/b.pem",
               "key": "/home/op/.config/fleet/cloud-standby/b.key"},
  "plans": {
    "anthropic-c": {
      "manager": "pool", "pair": "pair-bc", "failoverSeconds": 8,
      "provider": "anthropic",
      "adapter": {"path": "/abs/fleet/adapters/anthropic/fleet-anthropic", "sha256": "<bin/fleet adapter digest>"},
      "providerTarget": "default", "name": "standby-c", "generation": 1, "port": 18900,
      "profile": {"tools": {"git": "required"}, "os": "linux"},
      "node": {"hostname": "fleet-standby-c", "tags": ["tag:fleet-standby"]},
      "guestPort": 18877
    }
  }
}
```

- A chave de `plans` é o `protection.target` do Fleet. `manager`, `pair` e `failoverSeconds` têm de coincidir com o pedido.
- `provider` escolhe `anthropic` ou `openai`. O nome do executável em `adapter.path` tem de ser `fleet-<provider>`. O resumo segue o algoritmo de `fleet adapter digest`, incluindo o pacote Python do adaptador.
- `profile` aceita só `tools`, `agents` e `os: linux`.
- `node.tags` exige pelo menos uma etiqueta Tailscale.
- `bindSeconds` é opcional e vale 180 por omissão. `budgetSeconds` é opcional, vale 270 e fica abaixo do limite de 5 minutos do Fleet. `stateDir` também é opcional.
- `sessionProof` só existe na Anthropic e está ligado por omissão. Exige que C conheça `CLAUDE_CODE_REMOTE_SESSION_ID`. Desligá-lo deixa a ligação entre nó e sessão dependente só do arranque Linux.

Usa identidades RSA-3072. O LibreSSL 2.8.3 do Python do macOS não aceita ECDSA como servidor. O certificado de B tem de servir de âncora em C:

```sh
umask 077
openssl req -x509 -newkey rsa:3072 -nodes -days 30 -subj /CN=fleet-standby-b \
  -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,digitalSignature,keyCertSign \
  -keyout b.key -out b.pem
```

Na política do Fleet em B:

```json
"protection": {
  "target": "anthropic-c",
  "path": "/abs/fleet/adapters/cloud-standby/provision",
  "sha256": "<bin/fleet adapter digest .../provision>",
  "next": {"id": "pair-bc", "site": "source", "replaces": "pair-ab",
           "path": "/abs/fleet/adapters/cloud-standby/copy",
           "sha256": "<bin/fleet adapter digest .../copy>"}
}
```

Para validar sem efeitos externos, corre `adapters/cloud-standby/provision --check`. A validação lê os ficheiros e confere permissões, resumos do pacote, do Tailscale e do adaptador do fornecedor e a identidade TLS. Não contacta a rede nem o fornecedor.

## Ficheiro privado em C

O guest lê `~/.config/fleet/cloud-standby-guest.json`, com as mesmas regras de permissões. Não aceita `protection` no modelo, pelo que C não pode autorizar uma quarta VM.

```json
{
  "version": 1,
  "package": "<resumo do pacote>",
  "fleet": {"path": "/opt/fleet/fleet", "sha256": "<sha256>"},
  "openssl": {"path": "/usr/bin/openssl", "sha256": "<sha256>"},
  "listen": {"address": "127.0.0.1", "port": 18877},
  "peer": {"certificate": "/home/user/.config/fleet/b.pem"},
  "template": {"version": 1, "manager": {"id": "pool", "failoverSeconds": 8},
               "replica": {"id": "pair-bc", "site": "reserve"}}
}
```

`listen.address` aceita loopback ou um endereço `100.x`. No primeiro arranque, o guest gera a sua chave com o `openssl` fixado em `~/.local/state/fleet/cloud-standby-guest`. A chave nunca sai da VM. Só aceita o certificado de B exato. `readySeconds`, opcional, vale 20. `guest --check` valida o ficheiro.

## Capacidades recusadas

| Pedido | Resposta | Razão |
| --- | --- | --- |
| Fornecedor diferente de `anthropic` ou `openai` | `provider_unsupported` | Não há outro cliente aprovado. |
| `profile` com `server`, `transport`, `peers`, `scope`, `cpa`, `agentHomeSync`, `revision` ou `desktop` | `capability_unsupported` | Os adaptadores dos fornecedores bloqueiam estes campos ou não os comprovam. |
| `os` diferente de `linux` | `capability_unsupported` | As duas plataformas correm Linux. |
| `sessionProof` na OpenAI | `capability_unsupported` | A VM do Codex não conhece o UUID da tarefa. |
| Nó sem etiqueta configurada, duplicado ou com WhoIs divergente | `node_untagged`, `node_ambiguous`, `node_mismatch` | A identidade de rede não é única. |

## Dependências reais por comprovar

- B tem de correr num anfitrião com o adaptador do fornecedor operacional: `uv`, o relé `mac-chrome-mcp` e o perfil Chrome autenticado. Uma reserva B dentro de uma VM cloud não tem estes meios. O adaptador devolve então `provider_blocked` ou `provider_unavailable`.
- B precisa do cliente Tailscale ligado à tailnet, com `status --json` e `whois --json`.
- O ambiente cloud de C tem de fornecer o binário `fleet` e este pacote com os resumos fixados, o modelo local, o certificado de B e `openssl`. Também tem de juntar C à tailnet com o nome e a etiqueta configurados e de arrancar `guest` com um processo que sobreviva ao turno. Nenhum dos adaptadores dos fornecedores instala estes elementos. Os ensaios P02 juntaram nós efémeros por `tsnet` com aprovação do operador. Com Tailscale em espaço de utilizador, as ligações chegam a C por loopback. Por isso C autentica B só pelo certificado.
- Na Anthropic, o guest tem de ver `CLAUDE_CODE_REMOTE_SESSION_ID`. Na OpenAI, o `bootId` vem do `bootstrap`, que lê a preparação já enviada no `create`.

## Limites

- A ligação entre a sessão do fornecedor e o nó assenta no arranque Linux e, na Anthropic, no resumo da sessão. Estes valores vêm do texto da sessão lido pelo adaptador do fornecedor. Não há atestação do fornecedor.
- O primeiro contacto com C aceita o certificado que C apresenta e fixa-o depois de confirmar o nó, o arranque e a sessão. A partir daí qualquer mudança falha.
- A retoma de um `create` que ficou na intenção depende do diário do adaptador do fornecedor no mesmo anfitrião. Se esse diário se perder, a repetição pode criar outra sessão.
- C atende uma ligação de cada vez. Uma ligação TLS lenta de outro membro da tailnet pode atrasar a réplica até 10 segundos.
- A falta de resposta deixa a fila parada no Fleet até à intervenção do operador. O adaptador não arquiva nem destrói sessões. A prova de destruição e de fim de faturação continua por resolver nos adaptadores dos fornecedores.
- Não há medição de tempos nem ensaio de perda de B durante a substituição.

## Testes

```sh
cd adapters/cloud-standby
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -m unittest discover -s tests
```

Os 32 testes usam um adaptador de fornecedor, um Tailscale e um `fleet` simulados e um guest real com mTLS em loopback. Cobrem a validação estrita do protocolo, a aceitação das respostas pelas regras de `Engine.provision` e a paridade do resumo com `bin/fleet adapter digest` quando o binário existe. Também cobrem as permissões e os resumos fixados, a perda das respostas do fornecedor e de C, a unicidade da VM e as trocas de arranque, sessão, nó e certificado. Incluem ainda um cliente TLS estranho, uma base existente, um resumo de revisão errado, o observador parado ou sem sinal e a execução dos próprios executáveis com o ambiente do Fleet. Não usam rede externa, credenciais nem contas cloud.
