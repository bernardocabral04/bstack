# Reposição da reserva do transporte

Depois de [`RecoverListed`](operations.md#recuperar-o-transporte-no-gestor) (RC30) promover a reserva, essa reserva passa a ser a única cópia dos recibos de cada pedido. Com a reposição ativa, o gestor mantém automaticamente uma segunda cópia passiva, o `spare`. Se a reserva promovida perder os dados, o Fleet recupera os recibos a partir do `spare` sem reenviar nem repetir trabalho.

A funcionalidade é opcional. Sem `replenish.json`, o comportamento é o do RC30.

## Configuração privada

Cria `replenish.json` na pasta de transporte (`$FLEET_TRANSPORT_HOME` ou `$FLEET_DAEMON_TRANSPORT_HOME`) com `0600`. Aplicam-se as mesmas regras de `policy.json` e `endpoints.json`: dono, permissões, sem ligações simbólicas, JSON estrito e sem campos desconhecidos. O ficheiro é escrito pelo operador. O Fleet só o lê.

```json
{"version": 1, "destinations": [
  {"name": "ryzen", "generation": 2,
   "spare": {"argv": ["/usr/local/bin/fleet", "transport", "spool", "--queue", "/srv/fleet/q-spare",
                      "--role", "spare", "--name", "ryzen", "--generation", "2"],
             "timeoutSeconds": 20}}
]}
```

- Cada entrada tem de corresponder a um destino de `endpoints.json`, com o mesmo nome e a mesma geração.
- `spare.argv` segue as regras dos outros adaptadores e tem de ser diferente de `primary.argv` e de `reserve.argv`.
- Um ficheiro inválido ou inseguro bloqueia o `Preflight` com `replenish_invalid` ou `replenish_insecure`. O gestor termina com código 3 antes da eleição, sem consultar nenhuma fila.
- Para tolerar a perda física da reserva, coloca o `spare` noutra máquina ou noutro disco. O Fleet não consegue verificar onde fica.

## O papel `spare`

`fleet transport spool --role spare` é a fila de referência para este papel. Guarda cada operação em `OPERAÇÃO.spare.json`, apenas com identificador, resumo, destino, fase e eventos. Não guarda o conteúdo do pedido.

| Ação | Resposta |
| --- | --- |
| `hello` | Identidade |
| `status` por operação, ou por `requestId` com resumo | Fase copiada ou `absent` |
| `replicate` | Cria ou avança a cópia. Repetir a mesma fase não altera nada. Recuar ou mudar de fim dá `replica_diverged`. Outro resumo dá `operation_conflict` e outra operação para o mesmo ID dá `request_conflict`. |
| `take`, `submit`, `cancel`, `finish`, `acknowledge` | Recusa `spare_passive` |

O Fleet só envia `replicate` ao papel `spare`. Ao `spare` só envia `hello`, `status` e `replicate`. Um `spool` executor que partilhe a pasta por engano ignora os ficheiros `.spare.json`. O relé recusa `replicate`. Assim, o `spare` nunca entrega trabalho e não pode tornar-se um segundo executor.

## Integração em `RecoverListed`

Em cada passagem e para cada pedido listado cuja reserva já é a autoridade, `Replenish` corre sob `transport.lock`:

1. Lê a fase na reserva. É a única leitura da reserva nessa passagem.
2. Se a fase ainda não estiver copiada, envia `replicate` com essa fase. Depois lê o `spare` e só aceita a cópia se a fase lida for igual. Uma resposta perdida resolve-se por essa leitura e nunca se presume a escrita.
3. Grava `replica: {phase, at}` em `ops/ID.json` e um recibo `spare replicate FASE`.

Se a reserva responder `absent` para a operação, a perda está provada e `promoteSpare` lê o `spare`:

- Se a cópia for coerente, o `spare` passa a autoridade, com o recibo `spare promote authority`. A cópia pode estar atrás do diário, que conserva a fase mais avançada. Também pode estar à frente, quando um processo morreu entre a escrita no `spare` e a do diário. Não pode contradizer nenhum dos dois.
- Se a cópia tiver recuado ou tiver outro fim, o resultado é `blocked spare_divergent`. A autoridade mantém-se.
- Se o `spare` também responder `absent` depois de uma cópia confirmada, o pedido fica em quarentena com `conflict` e `blocked spare_lost`. Se nunca tiver havido cópia, o resultado é o do RC30: `uncertain authority_lost_record`.

Se faltar também o diário local, `restore` consulta a reserva. Se a reserva responder `absent` e houver `spare`, `restore` procura o pedido no `spare` pelo ID e pelo resumo fixado na concessão e reconstrói o diário com autoridade `spare` (`restored_from_spare`).

Com o `spare` como autoridade, nenhum comando volta a chamar uma fila para esse pedido. `status --refresh`, `recover` e `watch` leem apenas o diário. `revoke` grava o bloqueio, mas não envia `cancel`. Um pedido terminado fica `ok`. Um pedido por terminar fica `blocked executor_lost`. Para repetir o trabalho são precisos uma nova concessão e um novo ID.

### Resultados

| Estado | Razão | Significado | No gestor |
| --- | --- | --- | --- |
| `ok` | `replenished` | Cópia nova confirmada por leitura | Continua |
| `ok` | `replica_current` | Reserva e `spare` já coincidem | Continua |
| `ok` | `spare_promoted`, `restored_from_spare` | A reserva perdeu os dados. O recibo terminado vem do `spare`. | Continua |
| `uncertain` | `reserve_unreachable`, `spare_unconfirmed`, `spare_unreachable` | Falta uma confirmação | Repete no ciclo seguinte. Com `--once` termina com 5. |
| `blocked` | `spare_divergent` | O `spare` contradiz a reserva ou o diário | Liberta a titularidade e termina com 3 |
| `blocked` | `spare_lost` | Desapareceram as duas cópias. Quarentena. | Idem |
| `blocked` | `executor_lost` | O executor perdeu um pedido por terminar. O `spare` só guarda recibos. | Idem |

Um pedido terminado com as duas cópias iguais não gera chamadas. Repetir a passagem não altera o diário nem o `spare`.

## Garantias

- **Sem reenvio nem repetição.** A reposição não envia `submit`, `take` nem `cancel`, e não cria concessões. A cópia só contém fases lidas da reserva.
- **Um só executor.** O `spare` recusa todas as ações de execução e a promoção só o torna autoridade de recibos.
- **Verificação por leitura.** Cada cópia é confirmada por um `status` ao `spare` antes de ser gravada no diário.
- **Idempotência.** `replicate` é monótono e repetir a mesma fase não muda nada. O diário só avança depois da leitura.
- **Bloqueio de divergência.** Uma cópia que recua, muda de fim, de resumo ou de pedido bloqueia o pedido. O Fleet nunca escolhe uma das versões.

## Prova pela CLI

Tudo local e em pastas temporárias, sem rede, sem serviços e sem credenciais.

```sh
umask 077; unset CPA_POOL_KEY
T=$(mktemp -d); T=$(cd "$T" && pwd -P); go build -o "$T/fleet" ./cmd/fleet; F=$T/fleet
mkdir -m 700 "$T/home" "$T/primary" "$T/reserve" "$T/spare"
export FLEET_TRANSPORT_HOME=$T/home
printf '{"task":"marker"}' > "$T/pedido.json"; SUM=$($F transport digest < "$T/pedido.json")
# endpoints.json: primary com --mirror $T/reserve e reserve em $T/reserve (ver transport.md)
# replenish.json: spare em $T/spare com --role spare
# policy.json: g-1 → req-1, ryzen geração 2, payloadSha256 = $SUM; todos com 0600

$F transport send --to ryzen --generation 2 --grant g-1 --request-id req-1 < "$T/pedido.json"   # ok submitted
$F transport replenish --request-id req-1     # uncertain replenish_requires_reserve (5): a principal ainda é a autoridade
rm "$T/primary/"*.json                         # perda dos dados da principal
$F transport recover --request-id req-1       # ok recovered: a reserva é promovida
$F transport replenish --request-id req-1     # ok replenished
printf '{"version":1,"action":"take","role":"reserve","destination":{"name":"ryzen","generation":2}}\n' |
  $F transport spool --queue "$T/reserve" --role reserve --name ryzen --generation 2   # o destino fica active
$F transport replenish --request-id req-1     # ok replenished (active)
$F transport replenish --request-id req-1     # ok replica_current
rm "$T/reserve/"*.json                         # segunda perda
$F transport replenish --request-id req-1     # blocked executor_lost (3), autoridade spare
$F transport status --request-id req-1 --json # authority spare, remote active, replica.phase active
printf '{"version":1,"action":"take","role":"spare","destination":{"name":"ryzen","generation":2}}\n' |
  $F transport spool --queue "$T/spare" --role spare --name ryzen --generation 2       # rejected spare_passive
```

Com o gestor, a mesma sequência corre sozinha. Define `FLEET_DAEMON_TRANSPORT_HOME` com `recovery.json` e `replenish.json` e verifica `recovery-status.json` após cada ciclo.

Testes focados:

```sh
go test ./internal/transport -run 'Spare|Replenish' -count=1
go test ./cmd/fleet -run 'Replenish' -count=1
```

`internal/transport/spare_test.go` testa a fila passiva, a monotonia, os conflitos, as funções permitidas a cada papel, a recusa no relé e a validação de `replenish.json`. `cmd/fleet/transport_reserve_test.go` executa `RecoverListed` com processos adaptadores reais e o invólucro de falhas dos testes:

- promoção, cópia, conclusão e segunda perda com o diário perdido, seguidas de `restored_from_spare` e de passagens repetidas sem chamadas;
- segunda perda com trabalho `active`, resultando em `executor_lost`, sem `take` no `spare`, sem `cancel` e com um único `submit`;
- resposta de `replicate` perdida, `spare` em baixo e `kill -9` do processo `replenish` depois da escrita no `spare` e antes do diário, seguidos de promoção coerente;
- `spare` com outro fim (`spare_divergent`) e perda das duas cópias (`spare_lost`, quarentena);
- sem `replenish.json`, o comportamento do RC30 mantém-se e o `spare` não é chamado.

## Limites

- **A perda só se prova com `absent`.** Uma reserva inacessível, por exemplo uma máquina destruída que não responde, deixa o pedido `uncertain` indefinidamente. O Fleet não promove o `spare` por tempo esgotado, porque uma reserva apenas lenta poderia continuar a executar. A promoção nesse caso exige intervenção do operador.
- **A reserva antiga só fica bloqueada com uma sucessão.** Sem ela, se uma reserva responder `absent` e depois regressar com os dados, o Fleet já não fala com ela para esse pedido, mas também não a impede de executar. Para a excluir, usa a [substituição da reserva executora](#substituição-da-reserva-executora-rc32).
- **Só recibos.** O `spare` não guarda o conteúdo e não executa. Trabalho interrompido não é retomado: fica `executor_lost`.
- **Uma cópia por destino.** Depois de promovido, o `spare` não é reposto. Uma terceira cópia exige nova configuração e não é automática.
- **Atraso da cópia.** A cópia avança uma vez por ciclo do gestor. Uma fase confirmada pela reserva entre ciclos pode perder-se com ela. O diário local conserva-a se sobreviver.
- **Só no gestor e em `replenish`.** `transport watch` não faz reposição. `recover` e `status --refresh` também não.
- **Fila de referência local.** `spool --role spare` serve para pastas privadas num anfitrião ou partilhas de confiança. Falta um adaptador entre máquinas com autenticação limitada por destino. Neste ensaio do RC31 não foram usados rede, serviços reais nem contas.
- **Diário reconstruído.** `restored_from_spare` usa a hora de reconstrução e não recupera revogações locais que não chegaram ao destino, tal como `restore`.

## Substituição da reserva executora (RC32)

O `spare` só guarda recibos. Para continuar o trabalho noutra máquina, o operador autoriza uma **sucessão**: a reserva executora da geração N passa a ser a de uma geração N+1, o sucessor. O Fleet veda primeiro a fila antiga e só confia na vedação depois de a ler de volta. Só passa para o sucessor o trabalho que a fila vedada confirma como nunca entregue. A funcionalidade é opcional e convive com o `spare`. Sem `executors.json` e sem `successions` em `policy.json`, o comportamento é o do RC31.

### Configuração

`executors.json` (`0600`, mesmas regras dos outros ficheiros) declara a fila do sucessor:

```json
{"version": 1, "executors": [
  {"name": "ryzen", "generation": 3,
   "reserve": {"argv": ["/usr/local/bin/fleet", "transport", "spool", "--queue", "/srv/fleet/q-g3",
                        "--role", "reserve", "--name", "ryzen", "--generation", "3"], "timeoutSeconds": 20}}
]}
```

A geração tem de ser superior à de `endpoints.json`, e o `argv` tem de ser diferente do da principal, da reserva, do `spare` e de qualquer outro sucessor. Uma geração já substituída pode voltar a ser substituída, por exemplo 2 → 3 → 4. Nesse caso, a origem da segunda sucessão é a entrada da geração 3.

A autorização fica em `policy.json`, ao lado das concessões, com uma janela de no máximo uma hora:

```json
"successions": [{"id": "s-1", "destination": {"name": "ryzen", "generation": 2}, "successor": 3,
                 "issuedAt": "2026-12-23T10:00:00Z", "expiresAt": "2026-12-23T10:30:00Z"}]
```

Só pode haver uma sucessão por origem. Campos desconhecidos, sucessor não superior, janela inválida ou sucessor sem entrada em `executors.json` bloqueiam o `Preflight` com `policy_invalid`, `executors_invalid`, `executors_missing` ou `executor_not_configured`.

### Vedação na fila

`fleet transport spool --role reserve` aceita duas ações novas, que o Fleet só envia a uma reserva executora:

| Ação | Resposta |
| --- | --- |
| `fence` com `successor` | Grava `fence.json` na pasta da fila, uma única vez. Repetir para o mesmo sucessor devolve a vedação original. Outro sucessor recebe `fence_conflict`. |
| `handover` de uma operação | Só com a fila vedada e para o sucessor dela. Devolve o conteúdo apenas se a fase for `submitted`. Não altera a fila. |

Uma fila vedada responde apenas a `hello` e `status`, e as respostas incluem `fence`. `take`, `submit`, `cancel`, `finish` e `acknowledge` recebem `fenced`. Uma principal com `--mirror` para essa pasta fica vedada da mesma forma. A vedação é durável: um processo, um trabalhador ou uma principal antiga que regresse encontra-a. Um `fence.json` corrompido faz a fila falhar sem responder. O relé e o `spare` recusam `fence` e `handover`.

### Percurso

`fleet transport succeed --succession s-1` e cada passagem do gestor (`RecoverListed`) com uma sucessão dentro da janela fazem o seguinte, sob `transport.lock`:

1. Gravam a intenção em `succession/ryzen-2.json`. A partir daí, `send` para a geração 2 recebe `destination_fenced`.
2. Enviam `fence` à reserva antiga e confirmam a vedação com um `hello` novo. A resposta ao `fence` não basta. Sem leitura não há promoção: o resultado é `uncertain fence_unconfirmed` e o sucessor não é contactado. Não há promoção por tempo esgotado.
3. Confirmam com `hello` que o sucessor responde e não está vedado.
4. Para cada pedido cujo executor é a geração 2, leem a fase na fila vedada:

| Fase na fila vedada | Decisão | Resultado |
| --- | --- | --- |
| `submitted` | `handover` da fila antiga, verificação do resumo, `status` no sucessor e só depois `submit` com a mesma operação. Uma resposta perdida resolve-se por nova leitura. | `ok handed_over`, autoridade `successor` |
| `submitted` e revogado | Não passa | `ok withheld_revoked` |
| `active` ou `cancelling` | Começou antes da vedação e o efeito é incerto | `blocked effect_uncertain`, quarentena |
| `absent` com envio confirmado | A fila perdeu o pedido e pode tê-lo executado | `blocked effect_uncertain` |
| `absent` com envio ambíguo | Nunca chegou ao executor | `blocked lost_no_resend` |
| terminal | Fica na fila antiga, que continua legível | `ok` com a fase |
| sucessor com outra operação para o mesmo ID | Não escolhe | `blocked successor_conflict`, depois `effect_uncertain` |

Depois da passagem, `status --refresh`, `revoke`, `recover`, `watch` e `replenish` falam apenas com o sucessor, no papel `reserve` e com a geração 3. O `spare` continua a receber cópias da fase do sucessor e é promovido como no RC31 se o sucessor responder `absent`. Um pedido terminado ou em quarentena nunca é reenviado nem repetido.

Enquanto a autorização estiver dentro da janela, cada passagem repete `fence` e `hello` na fila antiga e `hello` no sucessor, mesmo sem pedidos pendentes. Estas chamadas não alteram nada. Retira a sucessão de `policy.json` depois de concluída para voltar a passagens sem chamadas.

Se a autorização expirar com pedidos ainda na fila vedada, o gestor reporta `uncertain succession_unauthorised` até haver nova autorização para o mesmo sucessor.

### Prova

Testes focados:

```sh
go test ./internal/transport -run 'Fenced|Succession' -count=1
go test ./cmd/fleet -run 'Succession' -count=1
```

`cmd/fleet/transport_succession_test.go` corre a CLI, as filas e os trabalhadores como processos separados: só passa trabalho nunca entregue; o executor e a principal antigos regressam e são recusados; não há promoção enquanto a fila antiga não responde; há uma autorização expirada; perdem-se respostas de `fence`, `handover` e `submit`; há `kill -9` depois da escrita no sucessor e depois da vedação, seguido da retoma por dois coordenadores em simultâneo e pelo gestor; há conflito de vedação e conflito no sucessor; há revogação antes da passagem; convive com o `spare`; e encadeia 2 → 3 → 4.

O ensaio com o binário compilado e a configuração distribuível está em `tests/cloud/rc32/executor`:

```sh
umask 077; unset CPA_POOL_KEY
python3 -I scripts/rc32_executor.py --out /tmp/rc32-evidence.json
```

### Limites

- **A exclusão depende da fila.** A vedação impede o trabalhador antigo de receber ou concluir trabalho através da fila. Não impede um processo que já tenha o conteúdo de produzir o efeito. Por isso, o que já começou fica em quarentena.
- **Uma fila destruída não se veda.** Se a fila antiga não responder, a sucessão fica `uncertain` indefinidamente. Não existe adaptador de vedação independente, por exemplo no armazenamento ou no fornecedor. Esse caso exige o operador.
- **Fila de referência local.** `spool` serve pastas privadas ou partilhas de confiança. O laboratório RC32 usou os canais SSH do Mac e TLS mútuo. Falta disponibilizar o transporte entre máquinas sem o Mac.
- **Novos envios.** Para enviar para o sucessor, o operador atualiza `endpoints.json` e emite concessões para a nova geração. A sucessão não cria concessões.
- **`status` sem atualização** lê só o diário. Um pedido à espera de passagem aparece com a fase antiga até à próxima passagem do gestor ou de `succeed`.
