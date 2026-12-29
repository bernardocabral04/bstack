# Reserva de destinos para continuidade

O comando `fleet continuity reserve` lê o [protocolo de reserva](continuity.md#contrato-de-reserva) pelo stdin. Foi feito para ser chamado por `fleet continuity migrate` no gestor que mantém o inventário. Só atribui destinos já existentes. Um limite de criação ou de custo acima de zero não autoriza compras.

1. Prepara um T3 de destino isolado. O ficheiro privado `migration.machine.identityFile` contém pelo menos 32 bytes aleatórios únicos. Guarda apenas o SHA-256 desse ficheiro em `workloads.migrationTargets`, com o nome da máquina como chave.
2. Em `workloads.targets`, autoriza a mesma máquina para `thread` com a geração e as identidades de arranque, ambiente e recurso verificadas. O perfil aprovado exige servidor. Uma tarefa OpenAI por turno não serve de destino.
3. No ficheiro privado de migração, fixa `reserve.command.argv` em `["/caminho/absoluto/bin/fleet","continuity","reserve"]` e `reserve.command.sha256` no SHA-256 desse executável. Usa um caminho sem ligações simbólicas. Para este programa define `maxCreates` e `maxCostCents` como zero. Os canais da origem e do destino continuam a exigir configuração própria.
4. Usa `fleet status --json` para ver as reservas ativas em `data.migrations`. O pedido inicial fixa o conteúdo e o ID. Se houver resposta perdida, volta a usar a mesma política de migração. Não atribuas outro destino depois da confirmação.

A fase `held` bloqueia o destino até `expiresAt`. O gestor aplica a expiração na próxima transação. Nunca atribui a máquina a um trabalho normal ou a outra migração enquanto reservada. A fase `committed` ignora o prazo. Um `release` atrasado não anula uma transferência confirmada.

Quando a thread tiver terminado e o destino tiver parado, o operador pode fechar a reserva com `fleet continuity reserve`. O documento usa `version: 1`, `op: "finish"`, o mesmo `requestId`, `job` e `generation` da migração e `confirmedStoppedIdentity` igual ao resumo da identidade do destino. Esta confirmação é uma declaração do operador. Não comprova sozinha a paragem, limpeza do disco ou libertação de uma VM pelo fornecedor.

Uma recusa do gestor como `reservation_active`, `request_conflict` ou `invalid_policy` chega em JSON com código 3. Conserva o ID e reconcilia a reserva existente. O código 5 significa que o resultado pode ser incerto. Após recuperação de um checkpoint, verifica os avisos `migration_held` e `migration_committed` antes de libertar ou substituir o destino. Uma máquina em quarentena não pode confirmar uma nova transferência.

## Atualizar e reverter

Na primeira reserva ou autorização `resumeProvisioned` persistida, a base passa à versão 9, ou 10 com réplica. Um trabalho de projeto com recolha exige 11 ou 12, respetivamente. Os gestores antigos não compreendem essas versões. Atualiza em conjunto os escritores e as réplicas. Ensaiar a reversão requer uma cópia isolada e reconciliação de qualquer trabalho posterior. Não reponhas uma base anterior sobre trabalho em curso.
