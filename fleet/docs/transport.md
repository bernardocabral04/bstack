# Transporte de trabalho · `fleet transport`

**[RC31 · Reposição da reserva](transport-reserve.md).** O gestor pode manter uma cópia passiva dos recibos após a promoção. A configuração é opcional. A cópia não aceita trabalho.

**[RC30 · Recuperação pelo gestor](operations.md#recuperar-o-transporte-no-gestor).** Definir `FLEET_DAEMON_TRANSPORT_HOME` em cada gestor autorizado e preparar a lista privada `recovery.json`. Após a eleição, o titular recupera os recibos pela reserva e escreve `recovery-status.json`. Uma lista não autoriza o envio de trabalho. O pulso de coordenação é independente da consulta à fila.

**RC29 em piloto supervisionado.** O Mac registou os pedidos e a fila do Ryzen entregou o trabalho. A CLI recuperou os recibos depois de perder os dois diários locais. O RC28 usou duas filas privadas no Mac e a interface autenticada de cada fornecedor.

A referência foi o percurso do RC26 e os módulos de [adapters/mesh](../adapters/mesh/README.md) (`scoped_work.py`, `transport_manager.py`, `transport_standby.py`). O código de produção não importa scripts nem testes.

## Comandos

```sh
fleet transport digest < pedido.json
fleet transport send --to DESTINO --generation N --grant ID --request-id ID < pedido.json
fleet transport status --request-id ID [--refresh]
fleet transport revoke --request-id ID
fleet transport recover --request-id ID
fleet transport replenish --request-id ID
fleet transport restore --request-id ID
fleet transport relay --home DIR
fleet transport list
fleet transport watch --once --json
```

Os comandos do operador aceitam `--json`. O adaptador `relay` lê e escreve uma única mensagem JSON. Códigos de saída: `0` ok, `2` argumentos inválidos, `3` bloqueado pela política, pela pasta ou em quarentena, `5` incerto ou falhado. Não existe `--fault` nem nenhuma ação que apague filas.

O pedido é um objeto JSON até 64 KiB. A CLI recusa chaves repetidas, texto adicional e UTF-8 inválido. Para fixar o resumo, usa `fleet transport digest` sobre o mesmo ficheiro. A compactação conserva a ordem dos campos e aplica o escape JSON do transporte.

`watch --once` percorre os pedidos pendentes. Consulta a fila responsável e tenta recuperar pela reserva se faltar a confirmação. Inclui revogações pendentes. Não cria concessões, envia trabalho ou chama `take`. Ignora pedidos concluídos e assinala os que precisam de revisão. Sem `--once` repete a leitura a cada 15 segundos e termina em caso de erro ou quarentena. Cada passagem emite uma resposta. Este processo é independente de `fleet daemon` e só arranca por pedido explícito.

## Pasta privada

`$FLEET_TRANSPORT_HOME` (absoluto) ou `~/.config/fleet/transport`. Tem de existir, pertencer ao utilizador, ter `0700`, não ser ligação simbólica nem estar dentro de um repositório Git. Os ficheiros do operador têm `0600`.

| Ficheiro | Quem escreve | Conteúdo |
| --- | --- | --- |
| `policy.json` | Operador | Concessões, uma por pedido |
| `endpoints.json` | Operador | Destinos com a fila principal e a reserva |
| `ops/ID.json` | Fleet | Estado e recibos de cada pedido |
| `ops/ID.restore` | Fleet | Concessão fixada antes da primeira tentativa de restauro |
| `relay/OPERAÇÃO.json` | Fleet | Pedido e última fase confirmada quando se usa o relé |
| `transport.lock` | Fleet | Exclusão entre comandos |

### `policy.json`

```json
{"version": 1, "grants": [
  {"id": "g-2026-12-22-1", "requestId": "req-1",
   "destination": {"name": "ryzen", "generation": 2},
   "issuedAt": "2026-12-22T10:00:00Z", "expiresAt": "2026-12-22T10:30:00Z",
   "payloadSha256": "opcional, 64 hexadecimais"}
]}
```

Cada concessão autoriza um único `requestId` para um destino com nome e geração exatos, durante no máximo uma hora. `payloadSha256` fixa também o conteúdo. Campos desconhecidos, IDs ou pedidos repetidos e prazos acima de uma hora invalidam a política inteira. O Fleet nunca escreve a política.

Recusas, sem reivindicação nem chamada à fila: `no_grant`, `grant_request_mismatch`, `grant_destination_mismatch`, `grant_not_yet_valid`, `grant_expired`, `grant_payload_mismatch`, `policy_missing|insecure|invalid`, `endpoints_*`, `unknown_destination`, `generation_mismatch`.

### `endpoints.json`

```json
{"version": 1, "destinations": [
  {"name": "ryzen", "generation": 2,
   "primary": {"argv": ["/usr/local/bin/fleet", "transport", "spool", "--queue", "/srv/fleet/q-primary",
                        "--mirror", "/srv/fleet/q-reserve", "--role", "primary", "--name", "ryzen", "--generation", "2"],
               "timeoutSeconds": 20},
   "reserve": {"argv": ["/usr/local/bin/fleet", "transport", "spool", "--queue", "/srv/fleet/q-reserve",
                        "--role", "reserve", "--name", "ryzen", "--generation", "2"]}}
]}
```

`argv[0]` tem de ser absoluto. O Fleet não acrescenta argumentos e passa apenas `PATH=/usr/bin:/bin`, `LANG` e `HOME`. O adaptador obtém as suas credenciais por conta própria. `timeoutSeconds` vai até 60, por omissão 20.

## Uma única fila de execução em máquina independente

Para usar o modo RC29, criar também a pasta privada `relay/` em `$FLEET_TRANSPORT_HOME`. Em cada destino configurar `primary.argv` com o caminho absoluto do Fleet seguido de `transport relay --home` e do caminho absoluto dessa pasta base. Configurar `reserve.argv` com o cliente que chega à fila de execução independente. Os argumentos são literais. Evitar apontar a reserva de volta ao relé. O limite de tempo do principal deve exceder o da reserva.

O relé grava o pedido antes de o encaminhar. Só confirma a resposta da reserva se corresponder à operação, destino, identificador e resumo. Recusa entregar trabalho, finalizar ou confirmar cancelamentos em nome do trabalhador. Desde o início, apenas a reserva aceita `take` do trabalhador. Assim, perder a cópia do relé não cria uma segunda fila que possa executar o mesmo pedido. A reserva recusa uma operação nova para um `requestId` já registado nessa fila. Conservar os registos enquanto uma concessão puder ser reutilizada.

### Recuperar recibos

- Com `ops/ID.json` presente, usar `recover`. O observador pode fazê-lo automaticamente.
- Se o diário tiver desaparecido, restaurar a política e os destinos de uma cópia fiável e usar `restore --request-id ID` para cada pedido conhecido. É necessário o `payloadSha256` original. O comando consulta a reserva por ID, resumo, destino e geração, sem enviar a tarefa. Pode ler um recibo após o fim do prazo da concessão. A hora de reconstrução substitui a hora original do registo local.
- Antes de consultar a reserva, a CLI fixa a concessão em `ops/ID.restore`. Uma interrupção ou resposta inconclusiva bloqueia `send` com `restore_pending`. Repetir apenas a consulta `restore` com a mesma concessão. Uma concessão diferente dá `restore_conflict`. Se já existir um registo local, o comando devolve `already_claimed`.
- Uma revogação que nunca chegou ao destino pode perder-se com o diário local. Confirmar a fase remota e revogar se necessário. Uma fila desaparecida ou uma resposta contraditória exige reconciliação. O mecanismo recupera o estado observado, sem reconstruir o historial local perdido.

## Garantias

1. **Envio único.** `send` grava `ops/ID.json` em modo exclusivo, com `fsync`, antes da única chamada `submit`. Um segundo `send` idêntico devolve `already_claimed`. Mudar a concessão, o conteúdo, o destino ou a geração com o mesmo ID dá `request_conflict`. Nenhum desses casos volta a chamar a fila.
2. **Perda ou ambiguidade.** Saída não nula, tempo esgotado, resposta mal formada ou que não coincida com o papel, destino, operação, pedido e resumo deixam o pedido `uncertain`. Só `recover` o resolve.
3. **Recuperação pela reserva.** `recover` confirma a identidade da reserva (`hello`) e lê a operação. Se a reserva a tiver com o mesmo resumo, a reserva passa a autoridade desse pedido e todas as chamadas seguintes vão só para ela. Se não a tiver, o pedido fica `lost` em quarentena (`lost_no_resend`). Dados contraditórios dão `conflict`. Para repetir o trabalho é preciso nova concessão e novo ID.
4. **Revogação.** `revoke` grava primeiro o bloqueio e depois pede `cancel` à autoridade atual. `submitted` passa a `cancelled`. `active` passa a `cancelling` até o destino confirmar. Trabalho já terminado fica `finished_before_revoke`. Sem resposta fica `cancel_pending` e `recover` aplica o cancelamento na reserva.
5. **Sem operações destrutivas.** O Fleet só envia `hello`, `submit`, `status` e `cancel`. A fila de referência não tem ações para apagar, purgar, simular perda ou injetar falhas. As falhas dos testes vêm de um invólucro que só existe nos testes.

Estados locais: `claimed`, `sent`, `uncertain`, `rejected`, `lost`, `conflict`. Cancelamento: `pending`, `requested`, `confirmed`, `finished`, `not_needed`. Cada passo acrescenta um recibo com hora, papel, ação e resultado.

## Protocolo do adaptador

Uma linha JSON no stdin e uma no stdout, código 0.

```json
{"version":1,"action":"submit","role":"primary","destination":{"name":"ryzen","generation":2},
 "operation":"32 hexadecimais","requestId":"req-1","digest":"sha256","payload":{}}
```

```json
{"version":1,"status":"ok","role":"primary","destination":{"name":"ryzen","generation":2},
 "operation":"…","requestId":"req-1","digest":"…","phase":"submitted"}
```

Fases: `submitted`, `active`, `cancelling`, `cancelled`, `done`, `failed`, `absent`. `status: "rejected"` num `submit` é uma recusa definitiva. A reserva tem de conter todos os eventos confirmados pela principal antes da confirmação.

**Fila de referência.** `fleet transport spool` guarda cada operação numa pasta privada e escreve primeiro no espelho (`--mirror`, a pasta da reserva) e só depois na principal. O destino usa as ações `take`, `finish` e `acknowledge`, que o Fleet nunca envia. Serve para um anfitrião ou pastas partilhadas de confiança. Não é um transporte entre máquinas.

Cada pasta pertence a um único destino e geração. A leitura valida a identidade e recalcula o resumo. Uma principal que regressa com dados diferentes da reserva bloqueia a operação divergente. A fila não entrega nem sobrescreve essa operação. Uma interrupção entre as duas escritas pode exigir reconciliação manual.

## Prova offline

```sh
go test ./internal/transport ./cmd/fleet -run 'Transport|Policy|Home|Spool|FleetActions' -count=1
scripts/smoke_transport.sh                 # ou FLEET_BIN=/abs/fleet scripts/smoke_transport.sh
```

`cmd/fleet/transport_test.go` usa o próprio binário de teste como processo adaptador. Cobre recusas sem chamada à fila (sem concessão, pedido, destino, prazo, conteúdo, política com `0644`, `--fault` e ação desconhecida), envio único, revogação durante o trabalho sem efeito, resposta perdida depois da escrita com recuperação pela reserva e um só efeito, resposta perdida antes da escrita com quarentena, revogação com a principal em baixo concluída na reserva e a lista de ações enviadas. `internal/transport` cobre a validação da política e da pasta, a lista de ações e a fila. O smoke repete o percurso principal com processos `fleet` separados.

## Instalador

Não há ficheiros externos. A fila de referência é o próprio executável `fleet`. O operador prepara `~/.config/fleet/transport` com `0700` e, se usar a fila local, as pastas das filas com `0700`. `policy.json` e `endpoints.json` ficam a cargo do operador.

## O que falta

- **Fila entre máquinas.** A ponte SSH do RC29 é um auxiliar de teste. Falta distribuir um adaptador com autenticação limitada por destino e uma segunda cópia recuperável da fila executora.
- **Bloqueio da antiga principal em modo espelhado.** A promoção é local e por pedido. O Fleet deixa de falar com a principal, mas não a impede de continuar a aceitar eventos do destino. No RC26 isto é feito pela fila.
- **Lado do destino.** Não há trabalhador integrado com T3 nem ligação a `scoped_work.py`. `take`, `finish` e `acknowledge` servem os testes e integrações simples. A confirmação ACP e o primeiro texto do RC25–RC26 não estão modelados.
- **Serviço.** O comando independente `transport watch` não participa na eleição. O modo integrado requer que cada reserva tenha a lista de pedidos, a política e os destinos preparados. Falta distribuir e atualizar esses dados automaticamente.
- **Política.** Concessões criadas à mão. Não há assinatura nem criação a partir de outra política.
- **Prova real.** Falta perder a máquina coordenadora durante uma inferência real e repor a redundância sem depender dela.
