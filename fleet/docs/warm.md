# Reserva de máquinas prontas · RC116

[Início](../README.md) · [Pool cloud](machine-pools.md#pool-cloud) · [Operação](operations.md) · [Adaptador Anthropic](../adapters/anthropic/README.md)

Na RC116, a recuperação do trabalho e a limpeza da pasta na Anthropic passaram após um corte do processo de envio. O resultado de sessão continua com `machineEligible=false`. A reserva automática requer uma prova própria da máquina.

Na RC115, o comando experimental `session-project-v1` da Anthropic só valida o resultado de uma sessão. Não inscreve máquinas nem alimenta a fila de reservas. O gestor continua a exigir uma prova válida de máquina para atribuir uma vaga.

Na RC114, a sonda de T3 da Anthropic foi recusada. O coordenador testou a validade de uma prova Git de sessão por 58 s, rejeitou a observação expirada e retomou o projeto noutra sessão. Nenhuma destas provas autoriza oferecer a VM como vaga.

Na RC113, a Anthropic recusou a sonda antes da atribuição. A Linux Box 2 confirmou a rejeição de uma presença T3 aos 61,141 s, após o limite de 58 s. Uma segunda presença, na Anthropic, expirou antes da admissão. Após assistência para a reconciliação, o coordenador confirmou o arquivo e substituiu a sessão. O projeto começou 17,671 s depois da presença renovada. Falta comprovar o percurso completo sem assistência.

Na RC112, uma preparação expirada ficou de fora da fila. A substituta recebeu o último ponto de controlo com outra identidade de arranque. O trabalho começou 16,670 s depois da presença renovada. A decisão de substituir a primeira sessão exigiu intervenção.

Na RC111, o trabalho começou 17,271 s depois da renovação da presença, dentro da janela de 58 s. A VM continuou a calcular durante a interrupção dos coordenadores. A retoma posterior ao prazo permitiu consultar o pedido inicial e recolher o resultado. Para uma nova atribuição continua a ser necessária uma presença válida.

Na RC110, após dois cortes de processo na mesma atribuição, o gestor recuperou o pedido em execução pelo recibo anterior. A retoma confirmou o resultado do terceiro turno sem pedir nova vaga nem reenviar trabalho. O arquivo não permite presumir libertação da VM.

A RC109 ligou uma geração autorizada na Anthropic à fila de um projeto fixo. O gestor renovou a presença antes de entregar o recibo. A espera na fila durou 18,874 s e o projeto começou 6,936 s depois da atribuição. A sessão foi arquivada sem voltar a oferecer a vaga. O adaptador usado é exclusivo do ensaio.

Na RC108, a fila também aceita projetos com revisão fixada na política `useWarmProjects`. É necessário ter uma geração já autorizada ao entrar na fila. O gestor volta a verificar a identidade e as permissões na atribuição. Uma nova geração não herda essa autorização. O ensaio de reposição automática na Anthropic executou apenas os desafios Git de laboratório.

A fila da RC107 guarda até 1024 pedidos da tarefa fixa Git e admite no máximo um por ciclo, por ordem de entrada. O gestor voltou a atribuir trabalho após a perda do cliente no Mac e na Linux Box 2. A opção não cria capacidade e não modifica a política de reposição. A reposição a frio na Anthropic foi um ensaio separado com intervenção.

Na RC106, o gestor recebeu pedidos após a preparação da reserva. Na Anthropic, a primeira atribuição demorou 152 ms e a reposição com uma VM já preparada demorou 781 ms. No laboratório local, a quarta tarefa recebeu `busy`. O cliente verificou a ausência de efeitos e aguardou uma vaga antes de reutilizar o mesmo ID.

Na RC105 a CLI observou 2 → 1 → 2 → 1 → 0 vagas. Passaram 769 ms da verificação de B à reposição e mais 139 ms até à atribuição de C. D já estava preparada. A reserva esgotou-se após a terceira atribuição. Continua por medir a espera com chegadas imprevistas.

Na RC104, a terceira sessão começou a ser preparada antes da primeira atribuição. O intervalo observado sem capacidade passou de 95,051 s para 52,621 s. O tempo entre o pedido da substituta e a sua atribuição aumentou de 82,805 s para 116,943 s. As duas retomas foram automáticas no segundo lote.

Na RC103, a CLI manteve duas atribuições ao mudar de processo. A reserva esgotou-se e o gestor aplicou o pedido de reposição original. Passaram 95,051 s entre as leituras de zero e uma máquina disponíveis. A terceira atribuição ocorreu 138 ms depois e voltou a esgotar a reserva.

Na RC102, a CLI encontrou capacidade para os três pedidos e atribuiu-os com intervalos de 840 ms e 854 ms. A reserva esgotou-se na última atribuição. O operador recuperou as provas Git após a falha do relé, quando a base descartável do gestor já tinha sido eliminada.

Na RC101, o coordenador guardou três pedidos e a CLI confirmou um recibo por máquina na mesma base. As três VMs foram usadas em sequência. Houve períodos sem capacidade elegível entre os arquivos e as novas atribuições. Para eliminar essas pausas, testar a preparação da substituta antes de retirar a última máquina disponível.

Na RC100, a CLI escolheu C 256 ms depois de iniciar a renovação de B. A verificação do recibo Git terminou antes da renovação, que foi aceite com 3,720 s de margem. A prova abrange um trabalho com uma segunda VM disponível. Ainda falta medir vários ciclos de renovação e reposição com trabalho em fila.

Na RC99, o gestor da CLI recebeu as leituras reais da Anthropic, recusou a atribuição durante a renovação e voltou a admitir duas máquinas. A nova prova de B foi aceite 11,073 s após expirar a anterior. Para assegurar capacidade durante a troca, manter outra máquina com prova válida até confirmar a renovação.

Na RC98, a primeira prova de substituição na Anthropic falhou por seis segundos. Na segunda, a máquina que continuou em serviço registou nove leituras durante a troca. O relatório chegou no fim do turno. Em laboratório, o gestor recebeu novas provas durante a reposição e atribuiu Git após expirar a primeira. Falta juntar os dois percursos.

Na RC97, as provas de presença das duas VMs tinham 8,493 s e 7,390 s na atribuição. A CLI escolheu B para Git enquanto aguardava a nova sonda de A. Aceitou a renovação de A com 5,283 s de idade. O transporte correu sem intervenção entre a preparação e o fecho do T3. Ainda depende do Chrome no Mac e de sessões previamente preparadas.

Na RC96, a CLI escolheu a segunda de duas VMs da Anthropic quando o adaptador suspendeu a renovação da primeira. As leituras tinham 45,663 s e 45,044 s na atribuição. A confirmação da ferramenta chegou pelas páginas das sessões. O teste não garante que um transporte automático mantenha as sondas dentro do prazo.

Na RC95, com `warm-presence-v1`, o gestor pede uma sonda independente após a criação da reserva ou verificação a pedido. A prova vale no máximo um minuto. O gestor confirma o prazo ao reservar e antes do envio. Uma expiração impede trabalho novo e permite consultar o recibo de trabalho anterior. Durante uma renovação pode escolher outra máquina com prova válida.

Na RC94, a preparação da reserva compilou o Fleet na sessão antes do teste. Cinco verificações do T3 e do perfil coincidiram com o projeto de outra sessão. O início combinado serve para medir concorrência. A admissão pelo gestor continua a exigir uma prova recente e independente da tarefa.

A RC93 confirmou verificações Git numa segunda sessão durante o projeto da primeira. O teste não renovou a prova de presença do T3. Manter a exigência de uma resposta recente antes de admitir trabalho.

Na RC92 em Podman, o gestor iniciou a retirada automática por idade e perdeu o processo principal antes de confirmar a libertação. O gestor de reserva assumiu o controlo em 5,820 s. A substituta ficou pronta 29,306 s após o corte. Os dois gestores partilhavam o computador e a base SQLite. O motor confirmou as duas libertações.

Na RC91, a CLI confirmou o T3 de uma VM da Anthropic três vezes após o turno. Em separado, o gestor repôs uma vaga três vezes em Podman. O motor local confirmou as quatro libertações. Os fornecedores continuam sem prova equivalente por VM.

O gestor mantém um pequeno número de servidores Anthropic já verificados para que uma tarefa não espere pela criação de uma VM. A RC78 confirmou cinco servidores T3 prontos, um sexto sob carga e a reposição num único Linux. A RC79 confirmou seis máquinas alojadas em simultâneo num ensaio curto. A RC80 repôs os cinco servidores na Anthropic após uma paragem deliberada. Na RC81, o gestor repôs os cinco no Mac com seis processos T3 reais. Na RC82, o gestor repôs os cinco em 61,452 s num ensaio alojado. **Falta confirmar libertações e repetir a rotação em serviço contínuo.** Depois de cada trabalho, uma máquina só volta a ser usada com [prova de limpeza](#reutilização-e-quarentena).

Na RC85, dois gestores partilharam uma base SQLite na Linux Box 2. A perda do processo principal com cinco servidores prontos levou à promoção da reserva em 22,686 s e à reposição em 101,137 s. A base e o recetor permaneceram disponíveis. Os seis servidores encerraram e as vagas continuaram ocupadas até haver prova de libertação.

Na prova de duração da RC86, o gestor repôs o grupo de três em 81,735 s. Em dez minutos observaram-se 48 grupos completos. A criação síncrona da substituta deixou as duas sobreviventes sem novas provas durante 83,614 s e 82,422 s. A validade de 55 s expirou em ambas.

Na RC88, o gestor eleito pode renovar a presença das outras gerações livres durante a criação de uma máquina da reserva. O adaptador precisa de atender leituras em paralelo e declarar `warm-presence-v1`. O gestor tenta renovar a cada terço do prazo de eleição, no máximo a cada 10 s. Consulta uma máquina de cada vez. Durante uma leitura a máquina pode aparecer como `updating`. Uma resposta lenta ou uma ronda demasiado longa ainda pode deixar expirar a prova. Nesse caso a máquina só pode receber trabalho após nova prova válida.

Na RC89, o adaptador de laboratório renovou as sondas das quatro máquinas durante a criação de uma quinta na Anthropic. A reposição demorou 83,202 s. O intervalo individual máximo observado foi de 14,269 s. Em seis das 14 leituras pelo menos uma das quatro máquinas estava em `updating`. Para atribuir um trabalho, confirmar `ready` no momento da seleção.

Na RC90, a candidata permite ativar as sondas no adaptador Anthropic com `cli.delivery.presence` e o recetor atualizado. Uma verificação inicia o diagnóstico por até 15 minutos. A seleção exclui máquinas em atualização e admite outra vaga pronta e autorizada. A submissão de trabalho novo de Git ou Bun exige outra prova dentro do bloqueio da máquina. A perda do T3 bloqueou o envio em Linux com o cliente Claude simulado. Manter a opção desligada na instalação diária.

Com as sondas desligadas, uma máquina Anthropic só conta como pronta durante cinco minutos após `verify`. O `observe` do adaptador não comprova o servidor, por isso a primeira sonda do gestor retira a prontidão. A reserva mostra então `proof_expired` e conserva as máquinas. A [verificação a pedido](#admissão-de-trabalho) permite voltar a verificar uma delas quando há trabalho.

### Observação por geração

Um adaptador que suporte o contrato de presença da RC81 pode declarar explicitamente `warm-presence-v1`. O gestor consulta as gerações da reserva em cada ciclo sem trabalho ativo. Uma prova vale no máximo um minuto. O gestor exige que a resposta corresponda à consulta, sessão, ambiente T3 e arranque. A ausência de resposta não justifica comprar uma substituta. Uma paragem comprovada pode permitir a reposição dentro dos limites, mas a vaga anterior continua ocupada até haver prova de libertação.

O valor `*` não ativa esta capacidade. A opção de presença da RC90 exige validação em sessões reais antes da ativação diária. A duração medida na RC81 exclui o intervalo entre ciclos do serviço.

### Reparar no mesmo arranque

Na RC83, a reserva passou a gerir as suas próprias reparações. A recuperação genérica do daemon continua a aplicar-se às máquinas fora da reserva. O perfil aprovado tem de permitir `lifecycle.autoRecover` e o adaptador deve declarar `warm-presence-v1`, `recover` e `warm-repair-v1`. O último exige recuperação e verificação sem criar outra máquina nem gastar um turno faturável. Manter esta opção desligada nos adaptadores alojados até existir essa prova.

Com défice de capacidade, uma prova recente de `t3_stopped` pode levar a uma única decisão `repair` por geração, mesmo no teto de vagas. A máquina tem de estar limpa, livre e fora da rotação, sem ligações nem integrações. Os dois passos exigem recibos novos com a mesma sessão, ambiente e arranque. Uma resposta incerta mantém a ocupação e impede outra tentativa automática. Só a prova individual de libertação permite reutilizar a vaga depois do arquivo.

A RC84 comprovou o reinício e a verificação durante um único turno real da Anthropic em 4,200 s. A operação depende do programa de diagnóstico continuar ativo enquanto o T3 está parado. Esta prova não autoriza a reparação no adaptador diário, que terá de demonstrar o mesmo comportamento entre trabalhos.

A reparação entre turnos da RC85 ficou sem recibo de arranque na Anthropic. O novo lançador exige que o processo filho confirme o início e que o T3 responda antes de devolver sucesso. Só o ensaio local passou com essa revisão.

Na RC86, o diagnóstico confirmou a receção do pedido e o arranque do T3 antes de o lançador devolver sucesso. O gestor repôs o servidor em 3,886 s após a paragem, induzida depois de a interface confirmar o fim do turno. A sessão, o arranque e o ambiente mantiveram-se. O processo em segundo plano sobreviveu ao turno e não foi necessária outra mensagem. O ensaio depende dessa sobrevivência e da confirmação pela interface. Falta integrar e validar estas condições no adaptador habitual antes de ativar a reparação diária.

## Política

```json
{
  "warm": {
    "profile": "pilot",
    "file": "/caminho/privado/pilot.yaml",
    "provider": "anthropic",
    "minReady": 5,
    "maxMachines": 6,
    "maxAgeSeconds": 7200,
    "retireBeforeSeconds": 900,
    "idleSeconds": 1800
  }
}
```

| Campo | Significado |
| --- | --- |
| `provider` | Só `anthropic`. Um turno OpenAI não deixa um servidor e é recusado |
| `minReady` | Máquinas livres e prontas a manter. As ocupadas não contam |
| `maxMachines` | Teto de tudo o que não tem libertação confirmada, incluindo criações incertas e sessões arquivadas. Até 100 |
| `maxAgeSeconds` | Idade máxima, contada desde o início da criação no fornecedor |
| `retireBeforeSeconds` | Margem de rotação, com um mínimo de 60. O dobro tem de ser inferior a `maxAgeSeconds`. Tem de chegar para criar uma máquina, retirar outra e confirmar a libertação |
| `idleSeconds` | Tempo que uma máquina livre acima de `minReady` espera antes de ser retirada |
| `maxCreationsPerDay` | Opcional. Teto de máquinas Anthropic criadas em 24 horas, seja qual for o preço. Pelo menos `minReady` |
| `drain` | Opcional. `true` [esvazia a reserva](#esvaziar-a-reserva) |

A política não aprova nada. O perfil precisa de `server: required` e do digest aprovado. O fornecedor precisa do adaptador fixado, de modo automático, custo conhecido, vagas e orçamento. Retirar a secção pára o controlador sem apagar as máquinas. Para as fechar, usa primeiro `drain`.

## Orçamento

Uma libertação confirmada devolve o lugar, não o dinheiro. Por isso a reserva respeita dois limites, ambos com o valor de `budgetCents`.

- **Em simultâneo.** O custo de todas as máquinas sem libertação confirmada, como em qualquer criação.
- **Em 24 horas.** O custo de todas as criações enviadas nesse período, incluindo as já libertadas, as incertas e as pedidas fora da reserva. Só limita as criações da reserva. Uma recusa do fornecedor antes de criar não conta.

O segundo limite é verificado ao propor a criação e outra vez na transação que a admite. Ao ser atingido aparece `daily_budget_exceeded`, com o instante em que volta a haver margem em `nextAttemptAt`. As máquinas continuam a sair no fim do prazo, por isso a reserva pode descer abaixo do objetivo até lá.

**Preço declarado não é despesa.** O Fleet não lê faturação. Todos os valores saem de `costCents`, por isso `cost.basis` é sempre `declared`. Se não souberes o preço, usa `null`: a criação fica bloqueada com `cost_unknown`. Zero é uma declaração de que não há preço por criação. Nesse caso o orçamento não limita a rotação e aparece `cost_not_limiting`. Define então `maxCreationsPerDay`, que conta também as criações incertas, as libertadas e as pedidas pelo pool cloud. Ao ser atingido aparece `daily_creations_exceeded`.

`fleet warm status --json` mostra os valores antes da primeira criação. São os da política, não os da faturação.

| Campo | Significado |
| --- | --- |
| `cost.unitCents`, `cost.peakCents` | Custo de uma criação e de `maxMachines` em simultâneo. `null` se for desconhecido |
| `cost.reservedCents`, `cost.unreleasedCents` | Valor retido agora e a parte retida por sessões arquivadas |
| `cost.last24hCents`, `cost.last24hCreations` | Criações enviadas em 24 horas, em todos os fornecedores |
| `cost.last24hMachines` | A parte que conta para `maxCreationsPerDay`. Uma tarefa OpenAI termina com o turno e não é uma máquina |
| `rotation.replacements24h`, `rotation.replacements24hCents` | Estimativa de substituições num dia sem trabalho e o seu custo |
| `rotation.obstacles` | O que vai impedir a rotação autónoma. Não impede o enchimento |

Os obstáculos são `daily_budget`, `daily_creations`, `peak_budget`, `cost_unknown`, `cost_not_limiting`, `provider_limit`, `no_spare_place` (teto igual ao objetivo) e `release_proof_missing` (o adaptador não declara `release-v1`). Com cinco máquinas, 7200 s de idade e 900 s de margem, a estimativa é de 80 substituições por dia. Um orçamento que só cobre as seis máquinas permite encher a reserva e fazer uma substituição. Com a mesma margem, 14 400 s dão 35 substituições e 28 800 s dão 16.

## Admissão de trabalho

Para despachar para a reserva, junta à mesma política a secção do [pool cloud](machine-pools.md#pool-cloud). Este exemplo permite utilizar máquinas preparadas e voltar a verificar uma prova expirada. Omite a criação dedicada para limitar a despesa.

```json
{
  "cloudPool": {
    "profile": "pilot",
    "file": "/caminho/privado/pilot.yaml",
    "commands": [["git-roundtrip-v1"]],
    "useWarm": true,
    "verifyOnDemand": true
  }
}
```

O pedido passa primeiro pelos alvos explícitos, depois pela reserva pronta. Só a tarefa fixa `git-roundtrip-v1` tem autorização dinâmica. O fornecedor Anthropic e o executor têm de coincidir e suportar `receipt-v1`. Não há autorização genérica para executar comandos.

Para trabalhos de projeto na candidata RC88, usar uma política separada com `cloudPool.useWarmProjects`. Cada comando tem de começar por `project-v1`, nome do projeto e resumo da fonte no formato `sha256:…`, seguidos dos argumentos exatos. O executor deve declarar `project-v1` e `receipt-v1`. O plano e a admissão escolhem entre as gerações prontas com autorização `compute` em `workloads.targets`. A autorização inclui a geração, a sessão, o ambiente T3 e o arranque. Uma substituta precisa de autorização própria.

Este modo exclui `cloudPool.targets`, `useWarm`, criação dedicada e verificação a pedido. Sem vaga elegível devolve `busy`. O gestor da reserva continua sujeito à sua própria política de reposição. Recolher e conferir o resultado antes do descarte. O descarte do resultado, por si só, mantém a máquina em quarentena.

Com `verifyOnDemand`, se não houver uma máquina pronta, escolhe-se uma máquina da reserva sem prova recente e ainda dentro do prazo. Só se aplica a perfis sem malha ou integrações. O plano mostra `verification_consumes_turn`. A execução custa um turno de verificação. A verificação e uma criação dedicada são mutuamente exclusivas para o mesmo pedido. Se a resposta se perder, consulta a operação e mantém o identificador. Se o resultado chegar tarde e a prova voltar a expirar, o pedido continua bloqueado.

Sem esta opção, uma máquina sem prova não é utilizada. Para permitir uma criação dedicada quando não existe um destino elegível acrescenta `"provision": "anthropic"`. Essa criação conta para o orçamento e o limite do fornecedor, separadamente do teto da reserva.

### Acordar a pedido na Anthropic

A RC74 acrescenta a opção `cloudPool.wakeOnDemand`, desligada por omissão. Exige `useWarm` e `verifyOnDemand`. Só um perfil com `lifecycle.autoRecover` ativo permite a recuperação automática. O perfil `pilot` do exemplo não a ativa. O gestor continua sem enviar mensagens periódicas para manter uma sessão viva.

Quando não há uma máquina pronta e um pedido Git autorizado precisa de revalidar uma geração elegível, o plano passa a mostrar `wake`, `recover-if-rebooted`, `verify` e `mesh`. Os avisos adicionais são `wake_consumes_turn` e `recovery_may_consume_turn`. Contar com dois turnos antes do trabalho, ou três se o arranque mudar. O trabalho tem consumo próprio.

O gestor guarda a decisão sobre a recuperação antes de chamar o adaptador. A retirada da autorização ou o início da margem de fecho impedem o envio seguinte. Uma resposta em falta exige a consulta do pedido original. A aceitação do trabalho exige a mesma geração e a mesma identidade verificadas, incluindo o arranque. O modo a pedido mantém a restrição a perfis sem integrações ou malha. O comando explícito [`wake`](operations.md) pode revalidar também as integrações e as ligações do perfil.

## Reutilização e quarentena

Um trabalho terminado só devolve a máquina à reserva se provar que não deixou nada. A regra lê os trabalhos registados. Um reinício, outro gestor ou um novo `verify` não a contornam.

Na RC89, `project_result_pending` impede retirar a máquina com um resultado de projeto pendente, mesmo em esvaziamento ou depois do prazo. Usar `fleet job collect ID --json`, verificar a revisão e os artefactos e só depois pedir `fleet job discard ID --json`. A máquina mantém a quarentena. O gestor pode retomar a sua própria retirada após o descarte. Uma retirada manual bloqueada continua a exigir intervenção do operador. O arquivo mantém a vaga ocupada até haver prova de libertação.

| Fim do trabalho | Máquina |
| --- | --- |
| `git-roundtrip-v1` com sucesso, código 0, recibo próprio e o adaptador Anthropic fixado na política | Volta a estar livre. O adaptador só devolve a prova depois de apagar o repositório temporário. Fica na VM uma marca por recibo, sem dados do projeto |
| Pedido recusado na admissão (`blocked`) | Volta a estar livre. Nada foi executado |
| Projeto com resultado por descartar | Conserva o executor e bloqueia a retirada com `project_result_pending` |
| Falha, outro comando, trabalho em modo `thread`, sem recibo ou com outro adaptador | `quarantined` com `cleanup_unproven`. Não aceita trabalho nem verificação e é retirada no ciclo seguinte possível |
| [Migração de uma thread](continuity.md) terminada, cancelada ou expirada | O mesmo. O destino é preparado antes da confirmação |
| Resposta incerta ou trabalho em curso | Continua `working`. Nunca é retirada nem reutilizada |
| Atividade `busy` sem um turno do Fleet nos cinco minutos anteriores | `quarantined` com `foreign_use`. Só sai no fim do prazo, porque alguém pode estar a usá-la |

Atualizar o adaptador põe em quarentena as máquinas que já trabalharam com a versão anterior. A quarentena mantém-se se retirares a secção `warm`, mas sem controlador ninguém retira a máquina.

Uma verificação a pedido pertence ao trabalho que a pagou. Enquanto a prova for válida, outro pedido não usa essa máquina e o controlador não a retira por rotação ou excesso.

## Ciclo

```sh
fleet warm status --json      # propõe o próximo passo, sem escrever
fleet warm reconcile --json   # executa no máximo um passo
```

O gestor executa um passo em cada ciclo. Em `data.action` ficam o tipo (`create`, `resume`, `cancel`, `reconcile`, `release` ou `retire`), o ID e o resultado. Com um gestor ativo, um cliente só coloca o pedido em fila.

1. Se uma operação da reserva ficou sem resposta, e for altura, [volta a consultá-la](#identidade-e-repetição).
2. Caso contrário, se faltar capacidade e nada impedir a criação, cria uma máquina.
3. Caso contrário, se for altura, [consulta a libertação](#confirmar-a-libertação) de uma máquina arquivada.
4. Caso contrário, retira uma máquina avariada, sem prova de limpeza, com perfil antigo ou fora do prazo.
5. Se houver mais de `minReady` máquinas utilizáveis, retira a que está em rotação ou a que excedeu `idleSeconds`.

Uma máquina entra em rotação pelo menos duas margens antes da idade máxima e continua a aceitar trabalho enquanto se prepara a substituta. Uma margem antes do fim deixa de aceitar trabalho. Se várias fecharem ao mesmo tempo, a mais antiga começa mais cedo, com uma margem por cada substituição que falta. Com cinco máquinas criadas juntas, 7200 s de idade e 900 s de margem, a primeira roda aos 30 minutos e a última aos 90. Para manter este intervalo com teto seis, `maxAgeSeconds` tem de ser pelo menos oito margens. Abaixo disso o intervalo encurta. Escolhe uma margem superior ao tempo de criação e à duração habitual das tarefas. Com `maxMachines` igual a `minReady` não há lugar para a substituta e a capacidade baixa durante a rotação.

Uma tarefa ativa ou incerta nunca é interrompida, mesmo depois do prazo. Aparece `work_past_deadline`. Se a tarefa for admitida mesmo antes da retirada, esta espera na fila.

### Esvaziar a reserva

Com `"drain": true` o gestor deixa de criar, retira as máquinas uma a uma e continua a confirmar as libertações. `fleet warm status` mostra `draining` até não restar nenhuma e depois sai com 0.

- Um trabalho em curso ou incerto termina primeiro. Uma máquina em `foreign_use` espera pelo fim do prazo.
- A reserva deixa de aceitar trabalho e verificações. Se o pool cloud tiver `provision`, continua a criar máquinas dedicadas. Retira-o também.
- A falta do perfil, do preço ou de orçamento não impede a saída. O adaptador tem de continuar fixado.
- Uma criação já enviada é reconciliada e concluída antes de sair, o que pode gastar turnos.

Retira `drain` para voltar a encher. As criações anteriores continuam a contar nos limites de 24 horas.

### Confirmar a libertação

A CLI distingue `cleanupActive` (limpezas em aberto) de `archivedUnverified` (arquivos sem prova de libertação ou sem identidade suficiente). A soma continua em `cleanupPending`. Enquanto houver casos por confirmar, `operation releases` mantém o código 5. Cada caso indica `state` e o obstáculo em `blocker`. Em `status`, `list --managed` e `inspect NOME --managed`, consulta `releaseState` e `releaseBlocker` na máquina.

O estado `archived_unverified` é calculado em cada leitura. Um trabalho ativo, ligação por fechar ou identidade ambígua mantém o caso em `cleanup_pending`. O arquivo preserva a reserva e permite reconciliar mais tarde. Só uma confirmação de libertação encerra o caso.

Para consultar as pendências e as confirmações já registadas, usar `fleet operation releases --json`. A referência de retirada permite seguir a mesma geração de `data.cases` para `data.settled`, mesmo que o nome tenha sido reutilizado. O instante `recordedAt` indica quando o gestor registou a confirmação. O custo faturado permanece desconhecido até haver uma fatura individual confirmada.

A operação documental da RC82 permite conferir um facto de cada vez com `fleet operation record-evidence --stdin --json`. Por omissão, só apresenta a decisão. O operador verifica a origem e o conteúdo antes de autorizar a gravação com `--confirm`. Uma fatura não liberta a vaga. Uma confirmação de libertação não fixa o custo. A primeira gravação de um comprovativo exige leitores e réplicas compatíveis com o formato 14.

O arquivo de uma sessão não prova que a VM deixou de existir. Uma máquina arquivada fica em `cleanup_pending` e ocupa o lugar até uma destas confirmações.

- **Operador.** `fleet operation confirm-release`, depois de verificar no fornecedor.
- **Fornecedor.** Só se o adaptador declarar `release-v1` em `supports`. O gestor envia a ação de leitura `check_release`, com `requestId`, nome, geração, `externalId` e `environmentId`. A libertação exige `status: ok`, `verified: true`, `reason: released` e os mesmos `externalId` e `environmentId`. Se vier `bootId`, tem de coincidir. A operação fica com `provider_confirmed_release`.

A resposta ao fecho nunca liberta a máquina, mesmo que diga `released` e `verified`. Fica `uncertain` com `cleanup_unconfirmed` até a consulta do arquivo a levar a `cleanup_pending`. Isto aplica-se a qualquer máquina Anthropic ou OpenAI, dentro ou fora da reserva.

Qualquer outra resposta a `check_release` mantém a máquina contada, incluindo `archived`, sessão não encontrada ou silêncio. A consulta repete-se aos 5, 10, 20 e 40 minutos e depois, no máximo, de hora a hora. Só o `fleet-anthropic-cli`, com `machines` configurado, responde a `check_release`, porque é o próprio operador que arranca os contentores. Passou em laboratório, sem sessões reais. Nos restantes casos não declares `release-v1`. Uma máquina arquivada antes de ter `environmentId` não consegue esta prova e precisa do operador.

## Identidade e repetição

Cada criação tem um ID e um nome derivados da sua posição na sequência da reserva. Dois controladores que leram o mesmo histórico pedem a mesma máquina. Uma máquina só pertence à reserva se a operação, o nome, a geração, o perfil pedido e a intenção coincidirem. Um nome igual não basta. Cada geração tem um único pedido de retirada. Uma recusa retoma esse mesmo pedido e uma falha definitiva não dá origem a outro.

Uma criação incerta impede novas criações até ser reconciliada. O gestor trata disso nas criações, verificações, sondas e retiradas da reserva.

- **Sem resposta.** Só consulta o pedido original, com `lookup`, `check_archive` ou a leitura do turno. Nunca o volta a enviar. Se o adaptador não tiver essa consulta, a operação espera pelo operador.
- **Preparação ou retirada recusada pelo adaptador.** Retoma com o mesmo `requestId`, por exemplo após `browser_busy`. Uma verificação a pedido recusada não é repetida, e a máquina sai no fim do prazo.
- **Sonda sem resposta.** A máquina conserva o lugar em `updating` e a leitura repete-se. Não é criada outra.
- **Cliente terminado a meio, sem gestor.** O próximo `fleet warm reconcile` continua o pedido. Se já tinha sido enviado, espera primeiro pelo fim do prazo de oito minutos e só o consulta. Com gestor configurado, só o gestor o faz, no mesmo prazo.
- **Recusada pelo próprio gestor ou com conflito de identidade.** Espera pelo operador.

Se a consulta confirmar a etapa, a operação segue para as seguintes, que podem gastar turnos. Tenta seis vezes por etapa, aos 5, 10, 20 e 40 minutos e depois de hora a hora, com `nextAttemptAt` a indicar a próxima. Se não resultar, usa `fleet operation resume ID`. Uma verificação confirmada por leitura vale desde o envio do turno original e pode já ter expirado.

Uma falha definitiva espera 5, 10, 20, 40 e depois 60 minutos. O próximo instante está em `nextAttemptAt`. Uma criação bloqueada antes de qualquer efeito retoma com o mesmo ID e os mesmos intervalos, ou é cancelada se deixar de ser necessária.

## Estados e bloqueios

| Estado | Efeito |
| --- | --- |
| `ready` | Aprovada, livre, dentro do prazo e observada nos últimos cinco minutos. É a única que aceita trabalho |
| `unproven`, `unapproved`, `updating` | Mantém o lugar sem contar como pronta. Uma substituta teria a mesma falta |
| `working` | Tem uma tarefa do Fleet ou a sessão está ocupada |
| `broken`, `obsolete`, `expired` | Pode ser retirada |
| `degraded`, `held` | Sem prova de avaria. Pode ter substituta e só sai no fim do prazo |
| `starting`, `retiring` | Operação em curso |
| `unresolved` | Precisa do operador |
| `quarantined` | Não aceita trabalho. `cleanup_unproven` é retirada pelo controlador e `foreign_use` espera pelo fim do prazo. Com outra razão há um conflito de identidade e precisa do operador |
| `cleanup_pending` | Arquivada, sem libertação confirmada. Ocupa lugar e orçamento |

`data.blockers` indica o que impede o objetivo ou a próxima rotação. Além dos obstáculos normais de uma criação, pode conter:

| Código | Ação |
| --- | --- |
| `proof_expired` | Repetir `verify` só quando houver trabalho. Consome um turno |
| `cleanup_pending` | [Confirmar a libertação](#confirmar-a-libertação) |
| `cleanup_unproven`, `foreign_use` | Consultar o trabalho ou a sessão. A substituição é automática se houver lugar |
| `draining` | Esperar. Ver [esvaziar a reserva](#esvaziar-a-reserva) |
| `daily_creations_exceeded` | Esperar por `nextAttemptAt` ou rever `maxCreationsPerDay` |
| `max_machines`, `capacity` | Esperar ou libertar máquinas |
| `daily_budget_exceeded` | Esperar por `nextAttemptAt` ou rever `budgetCents`. Ver [orçamento](#orçamento) |
| `creation_unresolved`, `operation_unresolved` | Esperar pela consulta indicada em `nextAttemptAt`. Sem data, consultar o ID em `machines` ou em `operation` e retomar |
| `creation_blocked`, `creation_cooldown` | Corrigir a causa. A retoma é automática |
| `retirement_unresolved` | A retirada terminou sem remover a máquina. Fechar à mão |
| `manager_inactive`, `replica_passive` | Repor o gestor. Nada é colocado em fila |
| `operation_in_progress`, `state_changed` | O próximo ciclo volta a avaliar |

## Limites

- Sem `release-v1`, a rotação não é autónoma. Com 5 e 6, a primeira retirada ocupa a única folga até o operador a confirmar. A partir daí a reserva perde capacidade à medida que as máquinas expiram.
- Com teto seis só há uma folga. Dois trabalhos ao mesmo tempo deixam quatro máquinas livres até um deles terminar. Um trabalho longo durante a rotação tem o mesmo efeito.
- `fleet-anthropic` só tem consulta para a criação e o fecho. Uma preparação ou verificação sem resposta precisa do operador. `fleet-anthropic-cli` também permite ler esses turnos.
- A consulta periódica de libertação só abrange máquinas da reserva. Para as criadas a pedido, o operador também pode confirmar a libertação por comprovativo individual.
- **Retenção das sondas.** Na RC60, o gestor retira sondas automáticas terminadas há pelo menos uma hora quando há uma observação posterior ou a geração terminou. Conserva as respostas `busy` da geração viva, os pedidos explícitos, os registos anteriores sem marca e os resultados incertos. O documento continua limitado a 16 MiB. Os trabalhos e as restantes operações continuam a ocupar espaço.
- **Pedidos simultâneos.** O plano não reserva uma vaga. A escolha de uma máquina pronta é confirmada na transação que guarda o pedido. Se outra tarefa já a ocupou, o gestor pode escolher outra elegível antes do envio. Uma resposta incerta exige reconciliação pelo ID original.
- O limite diário conta criações pelo custo declarado. Não conta turnos avulsos, como a verificação a pedido.
- Cada criação consome três turnos na Anthropic e outro no fecho. O controlador não envia mensagens para manter sessões vivas.
- Numa sessão usada fora do Fleet, a única indicação de atividade é o estado `busy` lido pela sonda. Não uses estas máquinas para trabalho manual.
- Perfis com malha ou integrações precisam das aprovações habituais em cada geração. Para uma reserva sem intervenção usa um perfil como `pilot`.
- O controlador não limpa o disco. A prova de limpeza depende da confiança na sessão e no adaptador fixado. Não é um atestado do fornecedor.

## Ensaio de admissão

O ensaio usa a CLI e a política de um HOME de laboratório para lançar pedidos simultâneos, confirmar que cada máquina recebe um só trabalho e verificar a reutilização. Sem `--turns` só lê e planeia. O ensaio de custos cobre o orçamento, a perda de respostas e a diferença entre arquivo e libertação com um fornecedor sintético. O ensaio com processos mede cinco trabalhos simultâneos, a rotação, a perda do gestor e a saída, e lista o que falta para a reserva cloud.
