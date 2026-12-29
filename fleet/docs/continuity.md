# Continuar uma thread noutra máquina · RC56

[Reserva](warm.md) · [Histórico T3](rc55-thread.md) · [Checkout Git](rc55-workspace.md) · Provas RC55 · Provas da migração

Para trocar de máquina com um só comando, segue [Migração orquestrada](#migração-orquestrada). As secções anteriores descrevem as peças que ela usa.

A unidade de recuperação é uma thread T3 isolada com um checkout Git. O Fleet guarda a conversa e os ficheiros juntos num recetor independente da origem. Depois de uma entrega planeada, o destino pode importar a mesma conversa. Se o turno ficou a meio, recebe o histórico e o trabalho por confirmar. Um restauro nunca envia mensagens, executa ferramentas do modelo ou inicia o T3.

## Preparação

Usa as versões correspondentes do Fleet nas duas máquinas e a mesma versão de T3. O RC55 foi ensaiado com T3 0.1.17 e Python 3.14 e 3.15. Usa apenas ambientes isolados de confiança. Não apontes o controlador a um T3 pessoal ou a um repositório partilhado.

Usa `umask 077`, pastas privadas 0700 e ficheiros 0600, com caminhos absolutos, sem ligações simbólicas. Guarda as políticas fora do checkout e do pacote. Os exemplos usam caminhos ilustrativos. Substitui os resumos pelos do manifesto de distribuição verificado.

1. Escolhe um anfitrião que sobreviva à perda da origem. Prepara uma pasta local dedicada à base. O recetor guarda apenas a última cópia confirmada. Protege o disco e o transporte, porque os dados contêm texto e código privados. O SHA-256 deteta corrupção. A autenticação depende do canal.
2. Prepara um ficheiro por geração no recetor. Usa o mesmo `job`, `threadId` e `directory`, mudando apenas `generation`. A geração inicial é 1. Para cada identidade de transporte, o operador fixa o ficheiro que essa identidade pode usar.
3. Inicializa a base uma vez com o controlador do pacote aprovado. A ausência posterior da base bloqueia os escritores. Não a recries sobre uma perda sem reconciliar a autoridade anterior.

```json
{
  "version": 1,
  "job": "lab",
  "threadId": "thread-demo",
  "generation": 1,
  "directory": "/srv/fleet-lab/store"
}
```

```sh
python3 -ISB /srv/fleet/scripts/continuity/vault.py init /srv/fleet-lab/one.json
```

Para receber cada pedido remoto, o canal autenticado executa `python3 -ISB /srv/fleet/scripts/continuity/vault.py serve /srv/fleet-lab/one.json`. Usa um comando forçado por geração, sem shell interativa nem acesso do cliente à configuração do recetor. O canal recebe um objeto JSON pelo stdin e devolve um pelo stdout. A CLI nunca acrescenta argumentos vindos do trabalho. Para um ensaio no mesmo anfitrião pode usar-se `"vault": "/srv/fleet-lab/one.json"` em vez de `vaultCommand`. Nesse modo a separação de autoridade é apenas lógica.

### Política na origem

```json
{
  "version": 1,
  "job": "lab",
  "threadId": "thread-demo",
  "generation": 1,
  "package": {
    "path": "/opt/fleet/version",
    "manifestSha256": "SHA256_DO_MANIFEST_JSON_DESTA_INSTALACAO"
  },
  "workspace": "/srv/job/project",
  "t3": "/srv/job/state",
  "intervalSeconds": 60,
  "vaultCommand": {
    "argv": ["/opt/fleet-private/channel", "one"],
    "sha256": "SHA256_DO_EXECUTAVEL_DO_CANAL"
  }
}
```

`workspace` tem de coincidir com a raiz do projeto da thread. `t3` é o diretório de `--base-dir`. O executável de transporte é fixado pelo operador, com um limite de 60 segundos por chamada, sem herdar variáveis de autenticação. O cliente precisa de acesso próprio e limitado ao recetor.

### Política na substituta

Usa a mesma identidade, `generation: 2`, o pacote local, o canal da segunda geração e `destination` com um caminho novo sob uma pasta privada. Podes omitir `workspace` e `t3` até à primeira escrita. Para passar a guardar nessa geração, aponta-os a `destination/workspace` e `destination/t3` e conserva `destination`. O ficheiro oculto `.claim-…` junto do destino vincula o pedido à substituta mesmo se a confirmação se perder. Não o copies para outra máquina.

## Troca planeada

```sh
# Origem, durante o trabalho
fleet continuity watch --policy /srv/job/one.json

# Substituta, em paralelo
fleet continuity follow --policy /srv/job/two.json

# Origem, após parar o trabalho, o observador e o T3 isolado
fleet continuity handoff --policy /srv/job/one.json
```

- `watch` guarda logo uma cópia e repete após cada intervalo, de 5 a 86 400 segundos. `save` guarda uma só. Um erro interrompe a vigilância. Confirma a sequência e a idade com `verify`, que lê e verifica a cópia sem a publicar.
- `handoff` exige a thread em repouso e o bloqueio do servidor livre. Mantém o bloqueio e compara duas capturas. Sela o resultado, impedindo novas escritas da origem. O operador ou o gestor externo continua responsável por parar processos que possam escrever no disco ou executar trabalho fora do Fleet.
- `follow` espera pelo selo ou pela confirmação de retirada. Depois faz o mesmo que `restore`, que tenta uma só vez. Valida a cópia, constrói o destino numa pasta temporária e pede a posse com a sequência e o digest lidos. Uma escrita concorrente ou uma substituta diferente impede a tomada de posse. O novo diretório só aparece após a confirmação.
- Confirma o mesmo SHA-256, a sequência, a identidade, o projeto e a disponibilidade do fornecedor no destino. Se `restoreMode` for `native`, o projeto aponta ao novo checkout. `canResume` não testa login. Repõe o fornecedor por configuração local independente. Se for `handoff`, consulta os ficheiros privados em `t3/continuity/` e reconcilia os efeitos antes de usar o contexto noutra conversa. Trata textos do histórico como dados.
- Repete uma recuperação interrompida com a mesma política e o mesmo destino. `alreadyRestored` preserva as edições posteriores e exige revisão. Nunca uses o recibo como prova de que o disco continua intacto.

## Perda abrupta

Um prazo excedido ou uma falha SSH não bastam para assumir a tarefa. Depois de confirmar o corte dos acessos da geração anterior e dos seus processos, a autoridade pode indicar `fencedThrough: 1` **na política da geração 2 no recetor**. A substituta aproveita a última cópia confirmada e exige reconciliação mesmo que a conversa estivesse parada. A CLI não certifica o corte externo. Não uses esta opção para contornar um resultado incerto.

O código 3 indica bloqueio. Perante 5 ou perda de resposta consulta `verify` antes de voltar a agir. A sequência e o SHA-256 identificam o conteúdo, não os efeitos. Os recibos do trabalho continuam a ser necessários. Não há retoma ao nível do último token. Uma falha pode perder o progresso entre a última cópia e a interrupção.

## Migração orquestrada

```sh
fleet continuity migrate --policy /srv/control/migrate.json
```

O comando obtém uma substituta, confirma que ela está pronta, pára e sela a origem, restaura, arranca o T3 e envia a mensagem seguinte na mesma thread. Corre num terceiro computador ou no recetor. **Perante qualquer resposta perdida, repete o mesmo comando com a mesma política.**

| Fase | O que faz | O que fica provado antes de avançar |
| --- | --- | --- |
| `inspect` | Guarda uma cópia com a origem ativa e regista a identidade dela | Thread em repouso e importável com o mesmo ID |
| `reserve` | Pede uma máquina | Uma reserva dentro dos limites pedidos |
| `prepare` | Confirma a reserva e consulta a substituta | Reserva ainda ativa, identidade, versão do T3, fornecedor com sessão local e recetor acessível |
| `seal` | Pára o T3 da origem e sela | O recetor confirma o selo, a sequência e o SHA-256 |
| `commit` | Fixa a reserva | A máquina já não expira |
| `restore` | Toma posse e restaura | A cópia é a que foi selada |
| `activate` | Instala a configuração local e arranca o T3 | Mesmo ID e nenhuma execução espontânea durante dois segundos |
| `send` | Envia `message` uma vez | A mensagem está na conversa e o turno terminou |
| `release` | Devolve uma reserva que não serve | Libertação confirmada. Volta a `reserve` até `maxAttempts` |

A origem só pára depois de haver uma substituta pronta. Uma recusa em `inspect`, `reserve` ou `prepare` deixa-a a trabalhar. Sem `message`, o comando termina com a thread pronta a receber mensagens.

**A origem nunca é o destino.** O nome dela segue sempre em `exclude`. Se o programa de reserva oferecer a mesma identidade com outro nome, a reserva é devolvida com `destination_is_source`. Uma máquina que foi origem numa geração anterior pode voltar a ser destino, desde que tenha uma política e um `destination` novos.

**Se a substituta morrer depois de reservada**, o comando devolve `transport_uncertain` em `prepare` e a origem continua a trabalhar. Repete-o. Antes de cada tentativa consulta `status` e só um `released` prova o fim da reserva. Nesse caso exclui a máquina, gasta uma tentativa e pede outra. A espera pode durar até `leaseSeconds`. A máquina excluída não volta a esta migração, mesmo que recupere.

### Política do orquestrador

```json
{
  "version": 1,
  "package": {"path": "/opt/fleet/version", "manifestSha256": "SHA256"},
  "job": "lab",
  "threadId": "thread-demo",
  "generation": 2,
  "state": "/srv/control/state",
  "vaultCommand": {"argv": ["/opt/fleet-private/receiver", "two"], "sha256": "SHA256"},
  "source": {"argv": ["/opt/fleet-private/source"], "sha256": "SHA256"},
  "destination": {"argv": ["/opt/fleet-private/destination"], "sha256": "SHA256"},
  "reserve": {
    "command": {"argv": ["/opt/fleet-private/reserve"], "sha256": "SHA256"},
    "profile": "pilot",
    "machines": ["vm-a", "vm-b"],
    "maxAttempts": 2,
    "leaseSeconds": 1800,
    "waitSeconds": 600,
    "maxCreates": 1,
    "maxCostCents": 150
  },
  "message": "Continua a tarefa.",
  "turnWaitSeconds": 600
}
```

- `generation` é a geração nova. A origem tem de ser a anterior. `vault` pode substituir `vaultCommand` se o recetor for local.
- `sourceMachine` é opcional: `{"name": "vm-a", "identity": "SHA-256 do identityFile"}`. Declara a máquina de origem. É obrigatório quando a origem já não responde em `inspect`, porque só o operador sabe qual era. Se a origem responder com outra identidade, o comando recusa com `source_mismatch`. Podes acrescentá-lo a uma migração bloqueada.
- `state` é uma pasta privada já existente. Guarda a fase, os pedidos e a cópia escolhida, sem o texto da mensagem. **Não a apagues a meio.** Depois da tomada de posse, a sua falta devolve `already_claimed`.
- `machines` é opcional e limita os nomes aceites. `maxAttempts` vai de 1 a 5, `leaseSeconds` de 300 a 86 400 e `maxCreates` é 0 ou 1. Cada recusa, expiração ou máquina inelegível gasta uma tentativa. Podes aumentar `maxAttempts` para continuar após `reservation_exhausted`. Se já estiver em 5, e só antes de `commit`, retira o ficheiro de `state` para recomeçar com pedidos novos. Mudar a identidade ou a mensagem devolve `policy_changed`.
- `waitSeconds` e `turnWaitSeconds` têm 600 por omissão. O tempo esgotado devolve `reservation_pending` ou `turn_pending`, e repetir o comando volta a consultar.

### Política em cada máquina

Usa os ficheiros `one.json` e `two.json` descritos acima e acrescenta `migration`. A origem precisa de `machine`, `t3Command` e `stop`. O destino precisa de todos os campos menos `stop`, que serve para uma migração posterior.

```json
{
  "migration": {
    "machine": {"name": "vm-a", "identityFile": "/srv/private/identity"},
    "t3Command": {"argv": ["/opt/t3/t3"], "sha256": "SHA256"},
    "stop": {"argv": ["/opt/fleet-private/t3-stop"], "sha256": "SHA256"},
    "start": {"argv": ["/opt/fleet-private/t3-start"], "sha256": "SHA256"},
    "provider": "codex",
    "providerCheck": {"argv": ["/opt/fleet-private/provider-check"], "sha256": "SHA256"},
    "providerSettings": {"path": "/srv/private/settings.json", "sha256": "SHA256"}
  }
}
```

O canal de cada máquina executa `fleet continuity serve --policy FICHEIRO`, com um pedido pelo stdin e uma resposta pelo stdout. Usa um comando forçado, como no recetor. O canal `destination` lê o campo `machine` do pedido e encaminha-o para essa máquina. Tem de recusar nomes que não conheça. O nome nunca entra em argumentos.

- `identityFile` é privado e tem pelo menos 32 bytes aleatórios, criados em cada instalação. A identidade é o seu SHA-256. Deteta uma troca de máquinas. Usa o mesmo ficheiro e o mesmo `name` quando a máquina é origem e quando é destino, iguais aos do programa de reserva. Guarda o SHA-256 fora da máquina, para a poderes declarar se ela se perder. O `name` da origem também tem de cumprir o formato dos nomes de reserva: até 63 minúsculas, algarismos e hífenes, sem começar por hífen. A autenticação continua a depender do canal.
- `stop` recebe `{"op":"stop","version":1}` e responde `{"stopped":true,"version":1}`. Tem de aceitar repetições e **impedir qualquer arranque automático posterior**. O Fleet confirma a paragem pelo bloqueio do servidor.
- `start` recebe `{"op":"start","version":1}`, lança o T3 com `--base-dir` em `destination/t3`, sem ficar à espera dele, e responde `{"started":true,"version":1}`. Também tem de aceitar repetições.
- `providerCheck` recebe `{"op":"providerCheck","provider":"codex","version":1}`. Só responde `{"provider":"codex","ready":true,"version":1}` depois de confirmar a sessão local desse fornecedor. Qualquer outra resposta conta como `provider_not_ready`.
- `providerSettings` é o `settings.json` do T3 preparado nessa máquina. O Fleet copia-o para a base restaurada e nunca o envia. Exige `continueThreadsAfterServerUpdate: false`, porque com outro valor o T3 repete turnos interrompidos ao arrancar.

### Contrato de reserva

Consulta a [configuração da reserva na CLI e o fecho de uma atribuição](migration-reservations.md).

O Fleet inclui um programa que cumpre este contrato para máquinas já preparadas. Usa `"command": {"argv": ["/opt/fleet/version/bin/fleet", "continuity", "reserve"], "sha256": "SHA256"}` e autoriza cada máquina em `workloads.migrationTargets` da política do gestor, com o nome e a identidade. Nunca cria uma VM, mesmo com `maxCreates: 1`. Noutra máquina, chama-o através de um canal fixado.

O programa `reserve.command` recebe um objeto JSON pelo stdin e tem 60 segundos para responder. Este é o pedido completo de `acquire`:

```json
{
  "version": 1,
  "op": "acquire",
  "requestId": "64 carateres hexadecimais",
  "attempt": 1,
  "job": "lab",
  "generation": 2,
  "profile": "pilot",
  "machines": ["vm-a", "vm-b"],
  "exclude": ["vm-origem"],
  "limits": {"machines": 1, "creates": 1, "costCents": 150, "leaseSeconds": 1800}
}
```

`status`, `commit` e `release` enviam apenas `version`, `op`, `requestId`, `job` e `generation`. `machines` é `null` quando a política não limita os nomes. `exclude` leva a origem e as substitutas já afastadas. O pedido não leva o ID da thread. A resposta tem código de saída 0 em todos os estados:

```json
{
  "version": 1,
  "requestId": "o mesmo",
  "job": "lab",
  "generation": 2,
  "state": "held",
  "machine": {"name": "vm-a", "identity": "SHA-256 do identityFile"},
  "expiresAt": 1798200000,
  "creates": 0,
  "costCents": 0
}
```

| `state` | Significado |
| --- | --- |
| `pending` | Em preparação. O Fleet consulta `status` de cinco em cinco segundos até `waitSeconds` |
| `held` | Uma máquina exclusiva até `expiresAt`, em segundos Unix |
| `committed` | Atribuída ao trabalho, sem prazo. `expiresAt` deixa de ser lido |
| `released` | Devolvida ou expirada. É definitivo para esse `requestId` |
| `refused` | Nada foi reservado, criado ou gasto. `reason` traz um código curto. É definitivo para esse `requestId`. Repetir o comando gasta outra tentativa |

O programa tem de cumprir estas regras:

1. Um `requestId` corresponde a uma reserva, no máximo, e cada par `job` e `generation` tem uma única reserva ativa. Repetir `acquire`, `commit` ou `release` devolve o estado atual sem repetir efeitos. Um `acquire` com o mesmo ID e outro conteúdo é um erro.
2. `creates` e `costCents` são os totais desse pedido. Uma resposta acima dos limites, com um nome excluído ou com um prazo superior ao pedido é devolvida com `reservation_out_of_bounds`.
3. Uma reserva `held` expira sozinha. `commit` só passa de `held` a `committed`. Se já expirou, responde `released`.
4. `release` liberta `pending` e `held`. Uma reserva `committed` mantém-se e a resposta diz isso. Libertar não garante que a VM foi destruída.
5. Terminar uma reserva `committed` é uma ação do operador, depois de parar a máquina. No programa do Fleet envia-se `op: "finish"` com `confirmedStoppedIdentity` igual à identidade da máquina. A migração nunca o faz.

Um erro usa o código de saída 3 com `{"error":"codigo_curto"}`, ou 5 se o resultado for incerto. Qualquer outra falha conta como resposta perdida.

### Contrato de entrega

Cada pedido a `source` e `destination` leva `version`, `op`, `job`, `threadId` e a `generation` dessa máquina. Os pedidos ao destino levam também `machine`, com o nome. Campos a mais ou em falta são recusados. A resposta repete a identidade e acrescenta `machine` com `name` e `identity`.

| Canal | `op` e campos próprios | Resposta |
| --- | --- | --- |
| `source` | `inspect` | `state` (`open` ou `sealed`), `provider`, `t3Version` |
| `source` | `seal` | `sequence`, `sha256` |
| `source` | `fenced` | `stopped: true` |
| `destination` | `prepare`: `provider`, `t3Version` | Os mesmos dois campos, lidos no destino |
| `destination` | `restore`: `sequence`, `sha256` | `restored`, `messages`, `requiresReconciliation` |
| `destination` | `activate` | `ready: true` |
| `destination` | `send`: `messageId`, `text` | `turn` |
| `destination` | `turn`: `messageId` | `turn`: `running`, `completed`, `failed`, `cancelled`, `interrupted` ou `rolled_back` |

O destino regista a intenção de envio em disco antes de chamar o T3. Depois disso só procura a mensagem na conversa. Se não a encontrar devolve `turn_uncertain` e nunca volta a enviar. O ficheiro oculto `.migrate-…`, junto do destino, guarda esse registo. Não o apagues nem copies.

### Resultado

Sucesso é código 0 com `outcome` igual a `continued` ou `ready`. O código 3 indica bloqueio e o 5 incerteza. Todas as respostas trazem `phase`, `attempt`, `requestId`, `machine` e `abrupt`, e `lastRefusal` depois de uma recusa.

| Código | O que fazer |
| --- | --- |
| `transport_uncertain`, `receiver_uncertain`, `worker_busy`, `release_uncertain` | Repor o canal e repetir |
| `thread_not_idle` | Esperar pelo fim do turno e repetir. Se aparecer em `seal`, confirma se o T3 da origem já parou. Não o reinicies sem reconciliar, porque pode repetir um turno interrompido |
| `native_required:…` | A thread não pode manter o ID. O sufixo é um código do [histórico T3](rc55-thread.md) |
| `source_not_fenced` | A origem não responde e não há prova de corte. Vê a secção seguinte |
| `source_undeclared` | A origem perdeu-se antes de ser identificada. Acrescenta `sourceMachine` e repete |
| `source_mismatch` | A origem que respondeu, a que ficou registada e `sourceMachine` não coincidem. Corrige o canal ou a declaração. Se o registo tiver uma declaração errada, e só antes de `commit`, retira o ficheiro de `state` |
| `source_busy` | O T3 da origem está ativo depois do selo ou da autorização. Pára-o antes de repetir |
| `reservation_refused` | Não há máquina elegível, contando com as excluídas. Corrige a causa e repete |
| `reservation_committed` | A máquina atribuída deixou de servir antes da troca. Corrige-a e repete, ou termina a reserva com `finish` |
| `turn_uncertain` | Consulta a thread no destino. Se confirmares que a mensagem não foi entregue, envia o mesmo texto à mão e repete o comando, que o reconhece |
| `turn_failed`, `turn_cancelled`, `turn_interrupted` | Final. Reconcilia os efeitos e continua na thread de destino. O Fleet não repete o turno |
| `reconciliation_required` | Final. O contexto está no destino e nada foi enviado |
| `thread_advanced` | Alguém escreveu no destino antes do envio. Continua à mão |

### Origem perdida

O silêncio da origem não é prova de perda. Se deixar de responder antes do selo, o comando bloqueia sem reservar ou restaurar. Se a perda acontecer durante o selo, fica incerto até o recetor o confirmar. Uma cópia já selada é prova suficiente e a migração continua sem a origem.

Depois de cortares os acessos e os processos da geração anterior, coloca `fencedThrough` no recetor como indicado em [Perda abrupta](#perda-abrupta) e repete. Se a origem nunca chegou a responder a esta migração, declara-a em `sourceMachine`, mesmo com a cópia já selada. A declaração impede que ela seja escolhida como destino. Não prova o corte. O destino recupera a última cópia, termina em `reconciliation_required` e não arranca o T3 nem envia mensagens. Se a origem ainda responder com o servidor ativo, a autorização é recusada com `source_busy`.

## Limites

O controlador aceita até 4096 ficheiros de pacote e 24 MiB antes da codificação base64. O módulo Git consegue restaurar sobre uma base aprovada, mas a CLI ainda exige uma cópia autossuficiente. Recusa worktrees ligados. As pastas ignoradas, o estado de autenticação, os segredos e os servidores ativos não são transportados como parte do ambiente. A deteção de credenciais em texto e código é parcial. Não uses a cópia para atravessar fronteiras de confiança.

A reserva incluída só atribui máquinas que o gestor já conhece e aprovou. Os canais, `stop`, `start` e `providerCheck` são preparados pelo operador em cada máquina, e a prontidão do fornecedor vale o que essa verificação testar.

- Uma substituta que morra depois de `commit` não é trocada. A reserva já não expira e, a partir de `restore`, a posse pode existir nessa máquina. Recupera-a e repete.
- O fim de uma reserva é o que o programa de reserva disser em `status`. Se ele não responder ou continuar a dizer `held`, a migração espera, mesmo que `expiresAt` já tenha passado no relógio local.
- Uma substituta saudável também é excluída se a reserva expirar antes de responder a `prepare`, por exemplo com o orquestrador parado. Com uma só máquina possível, o resultado é `reservation_refused` ou `reservation_exhausted`. Antes de `commit`, retira o ficheiro de `state` para a readmitir.
- A exclusão da origem vale o que valer a identidade. Uma origem reinstalada com outro `identityFile` e outro nome, ou uma declaração errada em `sourceMachine`, não é reconhecida.
- Abandonar uma migração depois de `commit` deixa a máquina atribuída. Pára-a e usa `finish` com o `requestId` da resposta.
- Um turno que comece entre a última verificação e `stop` é interrompido. A migração bloqueia sem selar, com a origem parada.
- Não há regresso automático à origem depois do selo. Para voltar, faz uma migração para a geração seguinte.
- O selo impede novas cópias da origem, mas não corta o acesso dela a sistemas externos.
- Com a origem inacessível, a versão do T3 e o fornecedor não são comparados com os da origem.
