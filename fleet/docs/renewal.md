# Renovação automática da autorização CPA · RC31, RC32 e RC56

[Início](../README.md) · [Operação](operations.md) · [Verificador de integrações](../adapters/integrations/README.md#cpa-por-autorização-limitada) · [Emissor partilhado](../adapters/issuer/README.md) · [Provisionamento](provision.md)

**Validado em laboratório com o catálogo Work.** O gestor Fleet eleito pode renovar, antes de expirar, a [autorização CPA limitada](../adapters/integrations/README.md#cpa-por-autorização-limitada) que o verificador emitiu para uma geração. Só para máquinas indicadas explicitamente e só com o emissor do operador. O Mac confirmou uma rotação, a recusa da chave anterior e o bloqueio após revogação. **No RC32**, com o [emissor partilhado](#estado-no-emissor-partilhado), um segundo coordenador sem estado local retomou e renovou entre processos independentes, com um pool sintético. **No RC56**, o emissor passou a gerir as chaves de um CLIProxyAPI real de laboratório. Falta ativá-lo no pool Work e provar o gestor Go, várias máquinas e uma VM cloud no mesmo ciclo.

## Revogação por geração

Com `cpa-revoke` em `mesh.supports`, o gestor acompanha as gerações indicadas em `FLEET_DAEMON_CPA_RENEW`. Quando uma sai de serviço, pede o corte ao emissor e volta a tentar até ter confirmação. Um simples `drain` deixa a autorização expirar. O [diagnóstico do serviço](service.md) lê `cpa-revocation.json` ao lado da base e assinala cortes pendentes em `revocations`. A ausência do ficheiro não prova um corte. Confirma também `fleet mesh ready` e o recibo do emissor antes de dar a retirada por concluída.

O corte só fecha com uma destas respostas da malha:

| Razão | Significado |
| --- | --- |
| `cpa_revoked` | A geração tinha uma autorização. Está revogada e o pool recusa as suas chaves |
| `cpa_retired` | A geração nunca recebeu uma autorização. O emissor fechou-a e recusa qualquer pedido atrasado |
| `cpa_superseded` | O emissor já serve uma geração mais recente |

Desde o RC56, `cpa_never_issued` mantém o corte pendente e é repetido de cinco em cinco minutos. Essa resposta só diz que o emissor ainda não tinha emitido nada. Um verificador já a caminho podia receber uma chave depois dela. Só a dá uma malha anterior ao RC56, por isso atualiza primeiro o emissor, depois a malha e por fim o gestor. Um corte que o gestor já tinha fechado com `cpa_never_issued` não é reaberto. Confirma-o com [`retire-generation`](../adapters/issuer/README.md#regras).

## Ativar

Por omissão está tudo desligado. São precisas três autorizações:

1. **Gestor.** `FLEET_DAEMON_CPA_RENEW=worker-03,worker-04` no ambiente de `fleet daemon start` ou `fleet daemon watch`, com `manager` local na política (sem `path`). A lista tem até 32 nomes únicos e válidos. Sem a variável, o gestor não muda. Uma lista inválida, um gestor remoto, o modo antigo sem `manager`, um observador com `protection` ou um verificador sem SHA-256 fixado dão `invalid_policy` antes da eleição.
2. **Verificador.** `apply.cpaRenew: true` na política privada do `fleet-integrations`.
3. **Máquina.** `cpaRenew: true` em `machines.NOME` ou `provision.NOME`, só com `cpaAuth: "grant"`. Caso contrário, devolve `config_invalid`.

A janela é `pools.REF.renewBeforeSeconds`, entre 1800 e 43200, com 7200 por omissão. Só é aceite num pool com `grant`.

Depois de alterar o verificador, atualiza `integrations.sha256` na política do Go. O Fleet recusa um executável com outro SHA-256.

No [serviço persistente](service.md), a opção `--cpa-renew` define a lista do gestor. O titular volta a consultar a política em cada ciclo.

## Ciclo

Depois de cada `tick` confirmado, o titular percorre a lista. Ignora a máquina, sem chamar o verificador, quando ela não existe, não está em `ready` ou `degraded`, não tem identidade aprovada em `trusted`, não exige CPA, não tem `bootId` ou tem uma operação por terminar. Também para quando deixa de ter confirmação recente da posse.

Para cada máquina devida chama o verificador fixado com `{"action":"cpa-renew"}`, o perfil completo e a identidade do inventário, como na etapa `integrations`. Cada chamada tem um `requestId` novo. O gestor grava o identificador e o estado `renewal_in_flight` antes de contactar o verificador. Se o processo morrer durante a chamada, o sucessor na mesma máquina respeita o prazo de cinco minutos desse registo antes de reconciliar. Não há uma segunda tentativa no mesmo ciclo.

O resultado fica em `cpa-renewal.json`, junto da base, com modo `0600`:

| Resultado | Próxima chamada |
| --- | --- |
| `ok`, `cpa_grant_current` ou `cpa_grant_renewed` | Um oitavo do tempo restante, entre 2 e 15 minutos |
| `uncertain` | 5 minutos. O verificador reconcilia, não volta a emitir |
| `cpa_grant_state_unavailable` | 5 minutos, sem emitir outra autorização |
| Restantes casos `blocked` ou `failed` sem paragem definitiva | 15 minutos |
| `cpa_grant_revoked`, `cpa_grant_state_mismatch`, divergência de identidade, geração ou ambiente, ou resposta de outra máquina (`reply_mismatch`) | Nunca, para esta geração e este ambiente (`stopped`) |

O Go só aceita `ok` com `verified`, o ID externo, o ambiente e o `bootId` do inventário e uma validade entre 10 minutos e 24 horas. Uma renovação tem de prolongar a validade anterior. Caso contrário regista `renewal_validity_invalid`. Uma geração nova recomeça do zero. Se não conseguir gravar o estado, o gestor para com `cpa_renewal_blocked` e liberta a posse. Com `--once`, um resultado `uncertain` termina com `cpa_renewal_uncertain`.

## No verificador

O `cpa-renew` usa o mesmo bloqueio por máquina de `integrations`, fixa a geração em `generations.json` e, para um modelo, exige a admissão. Nunca faz a primeira emissão. No modo local, sem registo em `grants.json` para a mesma geração, ambiente, ID externo, pool e endereço, devolve `cpa_renewal_no_grant`. Repetir o mesmo `requestId` devolve a resposta guardada sem efeitos.

1. Uma autorização revogada (`cpa_grant_revoked`) ou perdida e ainda válida (`cpa_renewal_orphaned`) bloqueia antes de contactar o destino.
2. Prova a identidade e o arranque. Uma emissão anterior sem resultado consulta o emissor com `status`.
3. Lê a chave no destino. Só a chave registada conta. Uma chave em falta, alheia ou expirada nunca é renovada.
4. Pede `/v1/models` com a chave atual. Se o pool a recusar dentro do prazo, conta como revogada.
5. Fora da janela devolve `cpa_grant_current`. Dentro dela, regista o pedido em `pending` e chama `ARGV… renew NOME GERAÇÃO AMBIENTE POOL GRANT RENOVAÇÃO`.
6. Antes de entregar, regista a autorização nova sem a chave. Entrega-a pelo stdin da sonda, substituindo só a chave reconhecida. Volta a provar a chave a partir do destino e só então a promove a atual, com `renewedFrom`.

### Contrato do emissor

O emissor tem de reconhecer `RENOVAÇÃO` como idempotente e responder numa linha JSON com saída 0:

```json
{"version":1,"pool":"work","renewal":"rn-…","state":"issued","grant":"g-02","key":"<chave>","expiresAt":"2026-12-24T08:00:00Z"}
{"version":1,"pool":"work","renewal":"rn-…","state":"revoked"}
{"version":1,"pool":"work","renewal":"rn-…","state":"refused"}
```

`refused` garante que nada foi emitido. A autorização nova tem de ter outro ID e outra chave, terminar depois da atual e durar no máximo 24 horas. Deve revogar a anterior quando a nova for usada ou quando a geração mudar.

`ARGV… status NOME GERAÇÃO AMBIENTE POOL GRANT RENOVAÇÃO` responde, sem chave, `absent`, `revoked` ou `issued` com `grant` e `expiresAt`. Uma resposta com chave é recusada.

O [`fleet-issuer`](../adapters/issuer/README.md) cumpre este contrato e acrescenta `lookup`, `confirm` e `revoke` para o modo partilhado.

### Incerteza

| Situação | Estado | Seguinte |
| --- | --- | --- |
| `renew` com timeout, saída diferente de 0 ou fora do contrato | `uncertain/cpa_renewal_unconfirmed` | `status`. `absent` permite um novo pedido com outro ID de renovação. `issued` cria `orphan`. `revoked` marca a revogação |
| `issued` fora do contrato | `blocked/cpa_renewal_invalid` | `orphan`. Não se entrega |
| Entrega sem resposta | `uncertain/cpa_renewal_unconfirmed` | Se o destino tiver a chave nova, promove-a. Se ainda tiver a antiga, cria `orphan` |
| Entrega recusada (`conflict`, `failed`) | `blocked/cpa_grant_install_failed` | `orphan` |

Enquanto houver `pending` ou um `orphan` ainda válido, nem `cpa-renew` nem `integrations` emitem outra autorização. A chave perdida nunca foi guardada e não pode ser entregue mais tarde. Revoga-a no emissor. O `orphan` deixa de bloquear depois do seu `expiresAt`.

## Estado no emissor partilhado

Por omissão (`grantState: "local"`), o estado fica em `grants.json` do coordenador que emitiu. Com `pools.REF.grantState: "issuer"` e o [`fleet-issuer`](../adapters/issuer/README.md) como `grant`, o estado autoritativo passa para o emissor e `grants.json` fica como cópia. Usa a mesma política em todos os coordenadores, cada um com o seu certificado de cliente.

- **Emissão.** `issue` leva também o ID externo e a impressão `m1-` observada. O emissor liga a autorização a essa identidade e devolve a mesma autorização a qualquer coordenador, enquanto for válida.
- **Consulta.** Antes de cada `integrations` com `cpaGrant` e de cada `cpa-renew`, depois de provar a identidade, o verificador chama `lookup`. O emissor só devolve o estado se a geração, o ambiente, o ID externo e a máquina coincidirem. Caso contrário, o verificador devolve `cpa_grant_state_mismatch` ou `stale_generation`. Uma geração retirada antes da primeira emissão dá `cpa_grant_revoked`. A resposta substitui o registo local. Um registo que o emissor não conhece é apagado e a chave correspondente deixa de contar (`cpa_grant_unrecognized`).
- **Retoma.** Com o estado no emissor, `cpa-renew` aceita uma geração que este coordenador ainda não adotou. A identidade prova-se como na admissão: pela entrada fixa em `machines` ou, com o modelo, pela derivação independente do ID externo. Só depois de uma resposta `ok` grava `generations.json` e `admitted.json`, com `admittedBy: "issuer:<requestId>"`.
- **Confirmação.** Depois de provar a chave nova a partir do destino, o verificador chama `confirm`. Só então o emissor retira a anterior do pool. Sem resposta fica `uncertain/cpa_renewal_unconfirmed` com a renovação pendente. O ciclo seguinte promove-a sem nova emissão.
- **Renovação de outro coordenador.** Uma renovação pendente recente de outro cliente dá `cpa_renewal_pending`. Ao fim de `pendingGraceSeconds` decide-se pelo destino. Com a chave nova instalada, promove-a e confirma. Com a antiga, cria `orphan` e pede `revoke`.
- **Chave perdida.** Num `orphan`, o verificador pede ao emissor que retire a chave do pool. Com a confirmação, o `orphan` deixa de bloquear e o ciclo seguinte pode renovar. Sem ela, bloqueia até expirar, como no modo local. Uma chave que o emissor não conseguiu retirar aparece em `lost` e também bloqueia.
- **Emissor sem resposta.** Sem `lookup`, a prova de uma chave atual já registada continua. Emitir ou renovar dá `cpa_grant_state_unavailable`.
- **Revogação.** `fleet-issuer revoke` no anfitrião do emissor chega a todos os coordenadores no `lookup` seguinte: `cpa_grant_revoked`.

## Razões novas

`cpa_grant_current`, `cpa_grant_renewed`, `cpa_grant_revoked`, `cpa_renewal_not_allowed`, `cpa_renewal_unsupported`, `cpa_renewal_unapproved`, `cpa_renewal_no_grant`, `cpa_renewal_pending`, `cpa_renewal_orphaned`, `cpa_renewal_unconfirmed`, `cpa_renewal_invalid`, `cpa_renewal_refused`. No modo partilhado: `cpa_grant_state_unavailable` e `cpa_grant_state_mismatch`. No Go: `machine_missing`, `machine_not_ready`, `machine_not_trusted`, `cpa_not_required`, `identity_unknown`, `machine_busy`, `reply_mismatch`, `renewal_validity_invalid`, `renewal_reason_unknown`.

## Limites

- **Um só controlador no modo local.** `grants.json` fica no anfitrião que emitiu. Depois de uma eleição noutra máquina, o novo titular recebe `cpa_renewal_no_grant` e não renova. A autorização expira no prazo. O [modo partilhado](#estado-no-emissor-partilhado) resolve este caso, mas depende de o emissor estar disponível.
- **Revogação.** O verificador só revoga, através do emissor partilhado, uma chave de renovação que não chegou ao destino. Uma recusa do pool dentro do prazo conta como revogação, mesmo que a causa seja outra. Para voltar a ter CPA é preciso uma geração nova.
- **Corrida com remoção.** O Go ignora máquinas com operações pendentes, mas uma remoção iniciada durante a chamada não é bloqueada. A entrega falha e a autorização nova fica `orphan`.
- **Emissor.** A idempotência de `RENOVAÇÃO`, a limitação ao pool e a revogação da anterior dependem do emissor do operador. O `fleet-issuer` cumpre-as contra um pool sintético e contra um CPA real de laboratório. Ver os [limites do CPA](../adapters/issuer/README.md#limites), que incluem pedidos já aceites e segredos Realtime.
- **Entre máquinas.** No RC32, dois clientes em máquinas diferentes usaram o mesmo emissor por TLS mútuo através do Mac. O pool era sintético. A leitura do catálogo Work no RC31 e a inferência no RC32 não validam a gestão de chaves. O RC56 validou-a num só computador.

## Testes

```bash
unset CPA_POOL_KEY; umask 077
(cd adapters/integrations && python3 -B -m unittest discover -s tests -p 'test_renewal.py')
(cd adapters/integrations && python3 -B -m unittest discover -s tests -p 'test_issuer_state.py')
(cd adapters/issuer && python3 -B -m unittest discover -s tests)
python3 -I -B scripts/rc32_issuer.py
go test -count=1 -run 'TestRenewal|CPA|NeverIssued' ./internal/control
```
