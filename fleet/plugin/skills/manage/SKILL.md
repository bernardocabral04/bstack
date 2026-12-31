---
name: manage
description: Usa a CLI Fleet para escolher máquinas, executar trabalho local ou cloud autorizado, verificar um pedido após perda de ligação, recuperar uma conversa ou diagnosticar falta de capacidade.
---

Confirma que `readlink -f "$(command -v fleet)"` aponta para a instalação aprovada. Corre `fleet version --json` antes de consultar o gestor. Exige `data.package` igual a `local_match`. Compara `data.version`, `fleetSha256`, `skillSha256` e `manifestSha256` com os valores aprovados disponíveis. A conferência local por si só não autentica a origem do pacote. Perante uma divergência, para antes de enviar trabalho.

```sh
fleet status --json
```

Exige `version: 1` no protocolo JSON. Usa `fleet monitor --json` para acompanhar alertas. Trata os que têm `notify: true`. Código 5 significa leitura incompleta. Quota e custo desconhecidos não autorizam despesa.

Perante `invalid_arguments` ou «Argumentos inválidos», confirma a versão e consulta `fleet run --help`. Em versões anteriores, consulta também `fleet --help` para ver os seletores de máquina e de grupo. Se a versão não reconhecer uma restrição necessária, para e indica qual falta. Nunca retires essa restrição para executar o pedido.

## Trabalhar numa máquina própria

Segue a política local de admissão e encaminhamento. Respeita o destino indicado pelo utilizador e os requisitos do trabalho. Se faltar capacidade, verifica a fila e as alternativas permitidas antes de pedir cloud. Um lugar ocupado ou um erro de ligação não autorizam uma criação.

1. Para uma máquina obrigatória usa `fleet run --machine NOME --home --dry-run -- COMANDO`. Se estiver indisponível, espera por ela. Para escolha automática, consulta `fleet pool list --json` e `fleet pool status NOME --json` e planeia com `fleet run --pool NOME --home --dry-run -- COMANDO`.
2. Confirma no plano que `target` corresponde ao destino autorizado, com `canRun: true` e sem bloqueios. Sem destino, segue [Falta de capacidade](#falta-de-capacidade). A resposta já vem em JSON e este percurso recusa `--json`. Um comando de projeto dispensa `--home` e, num destino remoto, exige um checkout limpo, com a mesma origem Git, revisão e pasta relativa nas duas máquinas. Se faltar uma cópia e houver um perfil de computação autorizado, consulta [Executar uma revisão aprovada](#executar-uma-revisão-aprovada).
3. Para um comando com efeitos ou que precises de recuperar, acrescenta `--request-id ID --wait-ready 60 --require-handshake` antes de `--` no plano e na execução. Guarda um ID único, sem dados pessoais. Exige `receipt.state` igual a `missing` no plano com destino. Para um destino remoto, exige também `poolAdmission: 1` e `handshakeChecked: true`. A máquina local dispensa a negociação SSH.
4. Se tiveres um SHA-256 aprovado para o binário do destino, segue [Confirmar o recetor](#confirmar-o-recetor) no plano e na execução. Para uma máquina remota de projeto com revisão fixada, exige também essa confirmação.
5. Retira apenas `--dry-run`. Guarda o stdout, o stderr e o código de saída. A linha `Fleet · NOME → DESTINO` anuncia a tentativa antes da entrega. Confirma o destino pelo recibo e o efeito pelo próprio trabalho, por exemplo com um resumo recalculado. Verifica a vaga em `fleet inspect DESTINO --json`, campo `data.heavy_jobs`.

Confere os temporários criados pelo teu comando no destino. Os ficheiros `executor/slot-N` podem ficar vazios depois de libertada a vaga. Preserva `pool-sends` e `pool-receipts` no estado do Fleet. Não apagues os registos de um pedido para voltar a usar o ID.

O plano pode repetir uma leitura sem resposta. Não espera por vagas. A execução com `--require-handshake` confirma o recetor na ligação de entrega antes de reservar o ID. «Comando por enviar» refere-se apenas à tentativa atual. O ID pode já estar reservado.

- Com `handshake_unsupported`, mantém a restrição e procura outro destino autorizado.
- Com `receipt_unconfirmed` ou `handshake_unconfirmed`, interrompe o envio. Confirma o acesso a `pool-receipt` ou `pool-admit`, respetivamente. Não retires as opções de proteção.
- `ssh_255_no_reply` indica que o SSH terminou com 255 sem resposta à negociação. A causa continua por confirmar. Mantém as proteções.
- Com `receipt_reserved` no destino ou `request_reserved` na origem, [consulta o recibo](#se-a-resposta-faltar-ou-o-código-for-255) e reconcilia a tentativa original. Isto também se aplica se a espera terminou entre reservar o ID e enviar o comando.

### Confirmar o recetor

Usa o resumo `fleetSha256` da plataforma de cada destino na distribuição aprovada. Para um projeto, usa a revisão Git completa aprovada, em minúsculas. Se faltar algum valor exigido, interrompe a preparação. Nunca adotes um resumo devolvido pelo próprio recetor como aprovação.

Para um destino remoto obrigatório, fixa a máquina.

```sh
fleet run --machine DESTINO --request-id ID --wait-ready 60 --require-handshake \
  --receiver-sha256 HEX --expect-head REV --dry-run -- COMANDO
```

Para deixar o Fleet escolher num grupo próprio, repete `--receiver-sha256 NOME=HEX` uma vez por membro remoto aprovado. Usa esta forma apenas se todos os destinos indicados forem válidos para o trabalho.

```sh
fleet run --pool GRUPO --request-id ID --wait-ready 60 --require-handshake \
  --receiver-sha256 MAQUINA_A=HEX_A --receiver-sha256 MAQUINA_B=HEX_B \
  --expect-head REV --dry-run -- COMANDO
```

`receiver_not_pinned` exclui um membro sem resumo, incluindo a origem. `--prefer` só pode indicar um membro aprovado. O destino escolhido pode mudar entre o plano e a execução. Confirma o destino efetivo no recibo. Se o grupo não tiver capacidade, mantém os resumos na espera.

Para trabalho independente substitui `--expect-head REV` por `--home`. Exige também `receiver.fleetSha256` igual ao resumo aprovado para `target`. Para o projeto confirma `receiver.head` igual à revisão e a presença de `receiver.checkoutSha256`. O plano comunica a pasta relativa e o resumo da cópia Git à máquina autorizada. A execução volta a verificar a instalação e a cópia.

Com `receiver_unsupported`, `receiver_unconfirmed` ou `receiver_mismatch`, para antes do envio. Verifica a versão, o pacote aprovado e o estado Git nas duas pontas. Conserva as restrições. Um plano sem `target` impede avançar, mesmo com código 0.

### Trabalho que deve terminar mesmo sem leitor

Para um comando remoto finito autorizado a continuar se perder a saída, acrescenta `--drain-output` ao plano com `--receiver-sha256` e à execução. Exige `receiver.drainOutput: true`. Com `output_drain_unsupported`, para antes de enviar. Não uses esta opção para uma tarefa interativa, um fluxo contínuo ou um programa que deva parar quando o leitor sair.

O recetor descarta a saída do canal fechado. Guarda o resultado necessário num artefacto do trabalho e verifica-o depois. A opção não protege de sinais de paragem, da perda do processo ou da máquina. Se a ligação cair, consulta o recibo e o efeito antes de decidires o passo seguinte.

### Se a resposta faltar ou o código for 255

Com ID numa máquina própria, usa `fleet pool receipt ID --wait 60 --json` na origem. Confirma `data.requestId` e `data.target`. A consulta aguarda até 60 segundos pelo recibo original, sem repetir o comando nem recuperar a saída. Para uma leitura imediata, omite `--wait 60`.

- Em `completed`, lê `data.exitCode` mesmo se a consulta devolver zero. Um programa pode terminar com 255 ou produzir efeitos antes de falhar.
- Em `refused`, o executor recusou o arranque.
- `request_not_found` com código 5 significa que a origem não encontrou o registo de envio. Antes do primeiro envio é normal. Confirma `missing` no plano. Se já houve uma tentativa, verifica a origem, o ID e o efeito no destino antes de agir.
- Em `missing` depois de reservar o ID ou `uncertain`, o código 5 com `result_uncertain` significa que o destino respondeu sem comprovar o desfecho. Preserva o ID e reconcilia o processo e o efeito. Não há erro de ligação para repetir.
- Uma espera admite uma única repetição automática da leitura se a ligação cair sem resposta. Perante `receipt_unconfirmed` depois da espera, preserva o ID e confirma o destino. Perante `route_changed` ou `sender_record_unconfirmed`, confirma a configuração e o registo originais antes de prosseguir.

Sem recibo conclusivo, verifica o processo, a vaga e o efeito esperado. Nunca troques de ID ou de máquina para repetir um envio incerto. Um pedido cloud ou `--on` usa [a consulta de trabalho gerido](#retomar-sem-duplicar).

## Pedir capacidade cloud

Os clientes oficiais e híbridos da OpenAI e da Anthropic não confirmam o modelo efetivo e o uso exclusivo da quota incluída. Perante `provider_turn_unconfirmed`, para antes de um novo turno, incluindo reposição ou reativação. Não troques de lançador, perfil ou ID. Podes consultar e reconciliar o pedido anterior, cancelá-lo ou arquivá-lo quando isso dispensar um novo turno. Um executor independente já autorizado pode continuar disponível com `--reuse-only`.

Para verificar uma conta autorizada, usa `fleet doctor provider openai --live --json` ou `fleet doctor provider anthropic --live --json`. A consulta pode contactar o fornecedor e ler preços, sem iniciar um turno. O código 3 indica os impedimentos em `data.blockers`. Com código 5 não há diagnóstico validado. Um login confirmado não autoriza um envio.

Se te indicaram um perfil dedicado, mantém `--client-profile NOME`. A opção lê `~/.config/fleet/FORNECEDOR-NOME.json`. O `--target NOME` escolhe uma entrada dentro desse ficheiro. Se a instalação for privada fora do prefixo habitual, invoca a CLI aprovada pelo caminho absoluto e acrescenta `--manifest-sha256 HEX` com o resumo aprovado do manifesto interno da plataforma. Se houver uma recusa, não retires estas opções nem mudes de conta.

Se a Anthropic devolver `usage_isolation_unconfirmed`, para. Com `checks.client=not_checked` a verificação do cliente ficou incompleta. Com `checks.client=ok` o executável foi confirmado, mas a consulta de quota continua sem prova de isolamento. Conserva as extensões existentes. Outro perfil exige aprovação própria.

Na Anthropic, usa apenas vagas com prova válida dentro dos limites da política. No Codex, trata cada pedido como uma tarefa individual. Se perderes o cliente, confirma o resultado e o fim do turno em separado. Um recibo Git prova o trabalho, mas pode faltar a confirmação de que o turno terminou.

O controlador Ardia do Codex exige o perfil `openai-task` no Mac e aprovação da política, conta, ambiente, modelo, quota e preço. Pelo pool cloud admite `git-roundtrip-v1`. Na RC148, com `revisionCheck` aprovado nos dois lados, admite ainda `git-revision-v1 PROJETO REVISÃO`. Usa os 40 dígitos hexadecimais aprovados. A operação lê os objetos Git sem executar o projeto. Confirma `revision_verified` e a saída 0. Uma árvore diferente dá 14. Consulta o fecho em separado.

`doctor cloud` avalia a criação automática. Se indicar `ardia_pool_required`, usa apenas o plano do pool autorizado. `doctor provider openai` verifica o cliente oficial. Para o Ardia, planeia `fleet run --pool cloud --request-id ID --dry-run --json -- git-revision-v1 PROJETO REVISAO`. Exige `data.obstacles` vazio, o aviso `task_turn_scoped` e as aprovações do controlador antes de retirar `--dry-run`. O plano não consulta a página.

- Em `failed` com `data.reason` igual a `not_created`, confirma o estado terminal e a libertação da reserva. Na RC149, `refusalDetail` pode indicar a causa antes do envio. Corrige-a antes de um novo pedido autorizado, com outro ID.
- Em `create_unconfirmed`, `turn_unfinished`, `submission_unconfirmed` ou `probe_revision`, mantém o ID e segue `nextAction` na operação original. Não abras outra tarefa nem troques de controlador.
- Com `capacity` ou o aviso `capacity_queue` no plano do Codex, para e consulta `fleet operation releases --json`. Um arquivo continua a ocupar a vaga até o gestor confirmar a libertação. Mudar de ID ou de pasta pessoal não a liberta.

1. Quando a política permitir cloud, consulta `fleet doctor cloud --profile PERFIL --file FICHEIRO --json` para o perfil de trabalho aprovado e `fleet warm status --json` para a reserva. Omite `--profile` e `--file` se os valores predefinidos forem os pretendidos. O código 3 com `no_eligible_provider` impede a criação automática. Mesmo assim, `data.reuse.slots` pode mostrar vagas para algum comando autorizado. Confirma o teu no plano. Não envies mensagens para manter sessões vivas.
2. Se existir `data.cloudPool`, exige `profileRelation: same` para aplicar o diagnóstico ao teu perfil. Em `routes`, distingue a prova Git (`git_proof`) de executar o projeto (`project_execution`). Lê `localObstacles` e `providerUnconfirmed`. Mesmo sem obstáculos locais, falta confirmar as condições do fornecedor. Apenas `reuse` usa uma vaga pronta. `verification` pode gastar um turno.
3. Para usar uma vaga pronta, planeia `fleet run --pool cloud --reuse-only --request-id ID --dry-run --json -- COMANDO`. Usa um ID estável sem dados pessoais. Exige `data.obstacles` vazio, o passo único `compute`, a revisão e os limites aprovados. Com `costBasis` igual a `additional_reservation`, zero cêntimos refere-se à nova reserva. Confirma a quota e o custo de executar o comando separadamente.
4. Retira apenas `--dry-run` para executar. Mantém `--reuse-only` mesmo depois de uma interrupção. Só quando houver autorização para criar ou reativar capacidade podes planear sem essa opção. Confere o novo plano antes do envio. Uma resposta `planned` com código 0 também pode conter bloqueios.
5. Confirma o trabalho com `fleet job status ID --json`. Exige `data.status` igual a `succeeded` e confirma o recibo em `data.receiptId`. Para um comando de projeto exige também `data.exitCode` igual a zero. No Codex, o diagnóstico com `data.reason` igual a `task_verified` não devolve código de saída. Na resposta inicial de `run`, se existir `data.job`, os campos do trabalho estão dentro desse objeto.
6. Se houver uma operação de fecho, acompanha-a com `fleet operation get ID_DA_OPERAÇÃO --json`. `cleanup_pending` indica que falta fechar a máquina. Confirma sempre o resultado do trabalho em separado.

### Retomar sem duplicar

Conserva o ID e os argumentos. Nunca reenvies um efeito só porque demorou.

- Perante `uncertain` na criação, consulta `fleet operation get ID_DA_OPERAÇÃO --json`. Em `missing_identity`, `duplicate_identity`, `duplicate_environment`, `identity_mismatch` ou `manual_reconciliation_required`, guarda os recibos e para. O operador precisa de confirmar a identidade e o efeito do pedido original. Mantém a reserva, mesmo que uma versão antiga sugira `resume`.
- Para as outras causas, segue `nextAction` dentro da autorização do pedido. Uma retoma pode avançar para etapas que gastam turnos. Só após `completed` retoma o trabalho original com o mesmo ID.
- `uncertain` no trabalho: consulta `fleet job status ID --json` até haver recibo.
- `running` depois da morte do cliente: o pedido fica reservado até oito minutos. Espera e retoma então a operação.

## Falta de capacidade

Identifica o motivo, indica o que falta para retomar e mantém a política como está.

| Sinal | Ação |
| --- | --- |
| `wait` com `slots`, `carga`, `RAM` ou `disco` | Nas máquinas próprias, se o destino ou todo o pool estiver autorizado, usa `--wait-ready 300` para esperar até cinco minutos no cliente. Sem autorização para todos os destinos possíveis, escolhe `--machine` e confirma o acesso. |
| `unconfirmed` | Consulta `probeIssue` em `fleet inspect NOME --json` ou no membro do grupo. Só repete uma leitura avulsa uma vez se faltar o campo ou indicar `ssh_timeout` ou `ssh_transport`. Depois de uma espera com `--wait-ready` considera o destino indisponível. |
| `ssh_timeout` | Se existir `probeTimeout`, indica se terminou o prazo da leitura local (`local_deadline`) ou se o cliente SSH comunicou a expiração (`ssh_reported`). Nenhum dos sinais justifica repetir um envio. |
| `ssh_confirmation`, `ssh_access` ou `ssh_host_key` | Exclui este destino. Indica se falta confirmar o acesso Tailscale, a permissão SSH ou a identidade do servidor. O acesso pelo T3 é independente. Se o plano já selecionou outro membro autorizado, confirma-o e prossegue nesse grupo. |
| `ssh_client`, `ssh_partial`, `worker_exit` ou `worker_reply` | Confirma o cliente SSH na origem ou a entrada e a versão do Fleet no destino. Usa outra máquina apenas se estiver autorizada e o pedido ainda não tiver sido enviado. |
| `provider_turn_unconfirmed` com `--reuse-only` | O executor escolhido exige um turno sem autorização confirmada. Interrompe o envio e conserva o ID. Esperar por outra vaga não resolve essa falta de autorização. |
| `turn_scoped` ou `dedicated_required` | Essa tarefa precisa de um turno OpenAI ou de uma máquina dedicada. Para e mantém `--reuse-only`. Uma nova vaga do grupo não resolve a recusa. |
| `compute_full` no plano ou `executor_full` numa operação em fila | A criação ou verificação de outra máquina pode já ter reservado a vaga. Consulta a operação existente com `fleet operation get ID_DA_OPERAÇÃO --json`. Se só fizeste um plano, espera e volta a simular com o mesmo ID. |
| `workload_mode_required` | Um pedido anterior à RC150 ficou sem indicação do executor. Confirma que está bloqueado antes da criação e sem efeito pendente. Se tens o pedido original aprovado, apresenta-o pela mesma via `--provision`, com o mesmo ID e os mesmos argumentos, para identificar o modo. Confere a operação antes de qualquer retoma autorizada. Se faltar o pedido exato, para. |
| `ready_capacity_required` ou `busy` com `--reuse-only` | Consulta o pedido e `fleet warm status --json`. Se existir `data.reuseExclusions`, segue a recomendação abaixo. Não cries outra geração nem entres em fila por iniciativa própria. |
| `busy` na cloud | Verifica as vagas do executor e os limites do fornecedor, incluindo gerações em `cleanup_pending`. Para um projeto limitado a destinos ocupados segue `wait` e conserva o ID. Não compres uma máquina para contornar a espera. |
| `provider_full` | O limite de criação foi atingido. Se a reserva tiver uma vaga pronta, confirma no plano se o pedido autorizado pode reutilizá-la sem criar outra máquina. |
| `cost_unknown`, `budget_exceeded`, `profile_not_approved`, `adapter_not_approved` | Falta uma decisão do operador |
| `invalid_policy` | Para e conserva o ID. A autorização pode ter mudado durante a espera. Confirma a política, o pedido e o plano antes de prosseguir. Não escolhas outro destino nem cries capacidade por causa desta recusa. |

Num plano de reutilização recusado, `data.reuseExclusions` conta as gerações do grupo por motivo, sem as identificar. `recommendation` indica o próximo passo e nunca autoriza um turno.

- `wait` permite esperar pelo executor, pelo fim do trabalho ou pela observação que o gestor renova. Repete apenas o plano com o mesmo ID.
- `renew_proof` pede uma prova recente. Se a presença estiver ativa e uma leitura tiver falhado, repete o plano após o próximo ciclo do gestor. Com `boot_changed`, uma verificação isolada não recupera o arranque. Só a tarefa fixa com despertar autorizado pode tentar a recuperação. Confere a autorização e o custo antes de propor um turno. Mantém `--reuse-only`.
- `request_authorization` exige rever a autorização da geração ou do fornecedor. Um novo turno continua bloqueado se faltarem garantias do modelo e da quota.
- `stop` pede que pares. Confere retiradas e criações em curso. Esperar por um arquivo não repõe a vaga.

## Conferir uma proposta recebida

Se já tens um diff autorizado para revisão local, confirma `fleet patch check --help`. Na RC151 indica o clone local, o commit completo aprovado, uma pasta nova absoluta fora de repositórios e cada ficheiro cujo âmbito foi aprovado. Não derives a lista de permissões do próprio diff.

```sh
fleet patch check --repo "$CLONE" --revision "$COMMIT" --path src/app.py \
  --test tests/test_app.py --out "$NOVA_PASTA" --json < proposta.diff
```

Repete `--path` e `--test` para ficheiros existentes. Usa `--new` e `--new-test` apenas para criações explícitas. Exige código 3, `review_required` e o mesmo relatório em `report.json`. Pede revisão humana de `changes.patch`. Quando existir `code.patch`, testa primeiro apenas o código com os testes originais, numa cópia aprovada e depois da revisão. Não apliques automaticamente nem uses a conferência como autorização de execução, envio ou publicação. Qualquer outra saída da conferência exige parar.

## Executar uma revisão aprovada

Com `project-v1`, o controlador pode enviar uma revisão Git aprovada sem a publicar ou exigir um clone no destino. Confirma que a política local permite transferir esse conteúdo. Só segue a árvore do commit indicado. Se a tarefa depende de alterações por gravar, usa a cópia de trabalho na origem ou o procedimento autorizado para as transferir. Indica sempre qual a revisão executada.

1. Confirma as capacidades `project-v1` e `receipt-v1`, o destino, a revisão, o SHA-256 do projeto e os argumentos exatos aprovados em `fleet-compute`. O resumo é do manifesto da revisão. Não o substituas pelo ID do commit.
2. Usa `fleet run --on PERFIL --request-id ID --json -- project-v1 NOME sha256:RESUMO COMANDO`. Para trabalho simultâneo usa outra máquina. Com resultado incerto preserva o destino e o ID e consulta `fleet job status ID --json`.
3. Após o fim, pede `fleet job collect ID --json`. Em `data.result` exige `status: collected`, confere `revision`, `sourceSha256`, o manifesto e os artefactos esperados. Só depois de confirmar a recolha e a autorização de limpeza usa `fleet job discard ID --json`. Exige `discarded` e o mesmo resumo do manifesto.

Uma máquina da reserva em esvaziamento ou que atingiu `closesAt` deixa de aceitar trabalho novo, mesmo quando indicada pelo nome. Acompanha os pedidos anteriores pelo ID original. O descarte do resultado permite a retirada da máquina. Só usa uma substituta depois de confirmar a nova geração e a respetiva autorização.

Perante `blocked / process_identity_unavailable`, o executor recusou preparar ou admitir esse projeto. Confirma o acesso à identificação do processo no destino (`ps` ou `/proc`). Não alargues permissões nem apagues pastas de preparação. Se o estado de outro envio continuar incerto, preserva o ID e reconcilia-o separadamente.

### Parar ou reconciliar um projeto

Se houver uma ordem explícita para parar um projeto, confirma o ID, a geração e o recibo originais. A operação requer `revoke-project-v1` e uma autorização de paragem própria. Usa `fleet job revoke-project ID --receipt HEX --json` uma vez. Se perderes a resposta, consulta `fleet job status ID --json` com o mesmo ID. Só `failed / revoked` confirma a paragem por revogação. Uma falha de ligação ou a perda de acesso não provam que o processo parou. O descarte do resultado exige autorização separada.

Se o supervisor se perder, conserva as provas e pede ao operador para confirmar o fim dos processos no executor. Após resolução explícita, exige que `job collect` devolva `failed / operator_resolved` em `data` e `unavailable / supervisor_lost` em `data.result`. Guarda o recibo e o resumo da declaração de perda. Só com autorização para eliminar a cópia incompleta usa `fleet job discard ID --loss-sha256 RESUMO --json` com esse `data.result.sha256`. Confirma `discarded` e o mesmo resumo. O trabalho continua a contar como falha.

## Recuperar ou fechar

- Para uma migração autorizada com políticas e canais preparados, usa `fleet continuity migrate --policy CAMINHO`. Se perderes a resposta, retoma com o mesmo ficheiro. Confirma a identidade da máquina, da thread e o resultado. Nunca libertes um destino que ainda possa executar a thread.
- Um turno concluído pode ter um checkpoint em curso. Perante `thread_not_idle`, `source_changed`, `source_not_fenced`, `turn_interrupted` ou `reconciliation_required`, verifica a origem e os recibos antes de continuar. Não repitas o turno.
- Uma conversa com transferência de contexto interna exige um leitor de `fleet-thread-state/2`. Com `thread_format_mismatch` ou `thread_format_unsupported`, preserva a reserva e o diário ainda ativos. Confirma o selo e a compatibilidade das duas pontas antes de agir.
- Na OpenAI, `task_verified` só abrange o turno. Para o interromper a pedido, usa `fleet job cancel-turn ID --json`. Confirma a paragem na operação original. Se o cliente desapareceu, o turno pode continuar. Para acompanhar a criação repete o pedido original com os mesmos argumentos e ID. Um novo ID pode gastar outro turno.
- Perante `dispatch_withdrawn` ou `observation_expired`, inspeciona a geração original e confirma a política ou a observação antes de retomar.
- Deixa os destinos partilhados ao gestor. Para retirar uma geração dedicada, confirma primeiro a propriedade e a ausência de trabalho com `fleet inspect NOME --managed --json`. Planeia `fleet destroy NOME --generation N --dry-run --json`. Para um efeito autorizado, substitui `--dry-run` por `--request-id ID`. Confirma a revogação.
- Consulta `fleet operation releases --json`. Tanto `cleanupActive` como `archivedUnverified` mantêm a reserva. O código 5 com zero limpezas ativas indica que ainda falta prova individual. Conserva a geração e o documento original em privado.
- Com prova do fornecedor, separa libertação e cobrança. Confere a geração e as referências atuais. Pré-visualiza cada facto com `fleet operation record-evidence --stdin --json < "$COMPROVATIVO"`. Só com o facto confirmado e autorização para o registar repete o mesmo comando e os mesmos dados com `--confirm` e o valor de `data.confirmation`. Uma fatura não liberta capacidade.
- Perante `identity_incomplete`, confirma o ambiente original. Perante `release_before_retirement`, pede esclarecimento sobre a hora indicada pelo fornecedor. Nunca substituas essa hora pela data do email. Em ambos os casos, mantém a reserva até haver prova válida.
