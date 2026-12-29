# Codex Cloud pela CLI oficial

[Adaptador OpenAI](../adapters/openai/README.md) · [O que falta](readiness.md) · [Compatibilidade](compatibility.md) · Provas RC62 · Provas RC61 · Provas RC60 · Provas RC57 · Provas RC56

**RC116 · Confirmação persistente**. Na mesma base, a ponte do Ardia arquivou a tarefa uma vez, descartou a primeira confirmação e verificou o estado por nova navegação. O recibo repetiu-se sem novo pedido. O estado `cleanup_pending` com motivo `archived` continua a aguardar prova de libertação.

**RC115 · Terminal no mesmo gestor**. Na prova pelo Ardia e Desktop, o adaptador recuperou o corte antes de Enter e os recibos tardios na mesma tarefa. O Git e os 21 testes passaram. O arquivo exigiu assistência. A prova continua limitada ao pedido Git e às verificações complementares do laboratório.

**RC114 · Pedido no pool cloud**. A RC109.1 confirmou o teste Git numa tarefa normal do Codex pelo pool com um adaptador de laboratório. O vídeo apareceu após 88,129 s. A ligação ao terminal e a leitura tardia do recibo exigiram intervenção. Os 21 testes passaram como verificação complementar na mesma tarefa. O arquivo deixou a libertação pendente. A prova usou o Ardia e o Desktop.

**RC113 · Retoma do Desktop**. O primeiro pedido do gestor falhou antes de assumir o controlo. O vídeo apareceu depois dos 30 s iniciais. Um segundo pedido local, vinculado ao primeiro, retomou a mesma tarefa sem consumir outro turno. Passaram os 21 testes e o arquivo foi confirmado. A prova usa o gestor local da RC109.1, uma ponte no Ardia e um destino de laboratório. Faltam a criação no pool cloud e a prova pela CLI oficial do Codex.

**RC112 · Tarefa normal no Codex**. A candidata lançou um adaptador de laboratório no Ardia. O turno informou que o ambiente estava indisponível e o painel de alterações não encontrou a branch. Na mesma tarefa, o Desktop deu acesso ao repositório, o executor confirmou a revisão e os 21 testes passaram. Houve intervenção na seleção do ambiente e na leitura da imagem. O percurso pelo gestor do pool e pela CLI oficial continua por validar.

**RC111 · Preparação pelo Ardia**. O desafio incorpora a identidade da tarefa de preparação e a conta observada. O Ardia abriu o terminal e carregou o executor, depois de corrigida a seleção do botão Desktop. O pedido da CLI confirmou 21 testes aprovados, o mesmo recibo e um único envio. Não se criou uma tarefa normal nem se publicou a imagem do laboratório.

**RC110 · Pedido da CLI ligado ao terminal do Codex**. O recibo de um trabalho local da CLI no Mac determinou o desafio enviado pelo Ardia ao executor preparado na VM. Os 21 testes passaram e as consultas repetidas devolveram o mesmo recibo. O lançamento dos testes ficou ligado ao Fleet, mas abrir o terminal e preparar o executor ainda exige assistência. Falta validar a execução numa tarefa criada pelo adaptador OpenAI.

**RC109 · Execução na montagem do Codex**. O terminal da VM de preparação executou 21 testes sobre cópias verificadas dos três ficheiros da revisão esperada. O leitor automático obteve o mesmo recibo em duas capturas. O arranque foi assistido e o recibo ainda não está associado a um pedido da CLI.

**RC108 · Checkout confirmado no terminal da VM**. Na preparação privada, o terminal abriu em `/workspace`. O Git confirmou o repositório em `/workspace/codex-cloud-lifetime-lab`, com a revisão e a árvore esperadas. O caminho não inclui a pasta do proprietário prevista no instalador da RC107. Esta prova cobre o checkout automático nessa VM. Falta confirmar a mesma montagem numa tarefa enviada pela CLI.

**RC107 · Rascunho privado no Ardia**. O instalador de checkout explícito ficou guardado apenas na conversa de preparação, com revisão fixada, SSH desligado e Git limitado ao repositório de laboratório. A preparação automática ocorreu antes da edição. Falta a saída da ferramenta para confirmar o checkout na VM. A RC97 mantém-se intacta.

**RC106 · Imagem e checkout**. A seleção de uma imagem guardada com `--env` omite o pedido de checkout do projeto local. A via automática de projeto selecionaria o ambiente predefinido. Os dois históricos da RC100 confirmaram a seleção da imagem privada sem prova da pasta.

**RC105 · Ficha do Codex no Ardia**. Confirmámos a sessão autenticada e o laboratório privado com Git restrito. A ficha não indica se a shell está disponível para o modelo nem a pasta onde executaria Git. Não houve novo turno.

**RC104 · Resultado da ferramenta**. O cliente terminou com código zero no pedido Git da RC100. A ferramenta devolveu 128 no painel original. A releitura do diário não recuperou essa prova. O arquivo voltou a ser confirmado na interface, sem reabertura ou novo turno.

**RC103 · Verificação antes do envio**. Os três históricos pertencem ao mesmo ambiente e cliente. O comando da RC100 ficou confirmado. A versão 0.177.4 omite eventos de execução no diário e não encontrei um seletor de ferramenta no cliente ou na imagem. A disponibilidade atual continua por confirmar. A verificação terminou sem gastar outro turno.

**RC102 · Pedido de shell direta**. GPT-6 Luna respondeu `NO_DIRECT_SHELL` ao pedido de leitura Git sem interface gráfica. O cliente terminou e o arquivo foi confirmado. A resposta não distingue indisponibilidade, recusa ou falha. Não há recibo de trabalho.

**RC101 · Cliente interrompido**. O cliente GPT-6 Luna atingiu o limite de cinco minutos. A atividade mostrou dificuldades ao introduzir o comando no terminal gráfico. O arquivo foi confirmado e o resultado do Git permanece desconhecido. Não repetir a operação.

**RC100 · Imagem confirmada**. A ferramenta Git executou e terminou com código 128 fora de um repositório. Numa sessão independente, a leitura do SHA-256 do Fleet instalado coincidiu com a imagem esperada. O operador confirmou automaticamente o arquivo dessa sessão. Ambas usaram GPT-6 Luna. Verificar a pasta de trabalho antes de depender de um checkout.

**RC99 · Modelo económico explícito**. Usar o modelo mais barato disponível para a sessão dentro da quota incluída. Confirmar o catálogo e os preços antes de reservar. A CLI recusou a opção local de esforço antes do envio. Com `--model gpt-6-luna`, a sessão mostrou GPT-6 Luna High e a ferramenta recusou o comando na sandbox. A CLI não emitiu recibo. O arquivo foi confirmado manualmente.

**RC98 · Recibo validado em Linux isolado**. O leitor de laboratório confere o invólucro completo do comando observado na RC97 e a saída original. A execução real no Codex terminou com o ambiente indisponível e sem prova de ferramenta. A reserva está consumida e o arquivo foi confirmado manualmente. Evitar novos turnos de diagnóstico antes de confirmar a disponibilidade da imagem.

**RC97 · Git confirmado por leitura independente**. A imagem privada com T3 pré-instalado permitiu executar Git num turno. O adaptador recusou a apresentação do comando com duração e invólucro. O leitor independente confirmou duas vezes o comando e a saída. A tarefa foi arquivada manualmente. Preservar a reserva consumida em `reconcile_only`. O endereço temporário usado na preparação foi retirado.

**RC96 · Descarga recusada no turno real**. A ferramenta devolveu HTTP 403 antes do arranque do T3. A CLI recusou o recibo e conservou a reserva. O operador confirmou o arquivo manual. Para uma nova imagem, verificar o T3 durante a preparação e configurar o turno com `fetchT3=false`. Esta alternativa passou na Linux Box 2 com o fornecedor simulado.

**RC95 · Conferência integrada no adaptador**. Em laboratório, o destino híbrido de `fleet-openai` envia a tarefa pela CLI oficial e compara duas leituras do comando e da saída no Chrome. Verifica de novo antes de arquivar. O modo estrito `fleet-openai-cli` recusa esta configuração. A prova em Linux usou T3, Fleet e Git reais com cliente e navegador simulados.

**RC94 · Saída da ferramenta verificada**. O observador leu automaticamente o comando e a saída em duas capturas da tarefa antes do arquivo. A prova cruzou o diário da CLI, a atividade no Chrome e o cálculo independente. A CLI continua sem eventos de comando nesse percurso. A tarefa permanece descartável.

**RC93 · Identidade durante um turno**. As duas leituras do arranque coincidiram durante os seis testes. O comando e a saída foram conferidos no detalhe da ferramenta na web. O leitor dos diários distingue três tarefas e mantém a identidade da máquina entre turnos indeterminada. Continuar a usar o Codex por tarefa.

**RC92 · Duas tarefas pela CLI**. A primeira indicou `FileNotFoundError` na identificação do arranque. Uma tarefa descartável devolveu o cálculo exato em 68 s sem depender da identidade da VM. O cliente registou apenas mensagens. Preservar a exigência de identidade para máquinas reutilizáveis. As duas conversas ficaram arquivadas.

**RC91 · Imagem privada verificada**. O executor pré-instalado passou seis testes na VM de preparação. O Mac confirmou o relatório e a releitura. A execução usou o terminal web.

**RC90 · Sem confirmação do executor**. Um turno de 8 s terminou com `FLEET_RC90_FAILED`. O recetor não entregou o projeto e não recebeu um recibo. A tarefa ficou arquivada. Manter `reconcile_only` e conservar o pedido original. O percurso HTTPS passou separadamente em Linux com imagem simulada.

**RC89 · Projeto de ocupação de vagas**. O cliente confirmou o fim do turno em 60 s. Um segundo algoritmo reproduziu os 58 bytes do relatório de 128 reservas sintéticas. O envio dos ficheiros no pedido e a leitura da mensagem final ainda não oferecem um recibo de execução pelo transporte `project-v1`. O arquivo foi confirmado na interface.

**RC87 · Tarefa individual de compatibilidade**. O cliente dedicado confirmou um turno em 53 s, com os quatro perfis e a recusa de um perfil desconhecido. O resultado veio na mensagem final. O arquivo foi confirmado à parte. A recuperação dos seis turnos da RC85 sem cliente continua por demonstrar.

**RC86 · Reconciliação sem Chrome**. Os seis trabalhos da RC85 ficaram verificados sem reenviar mensagens. A leitura de histórico do cliente dedicado devolveu `thread not loaded` nas seis sessões. A conclusão do trabalho e o fim do turno são independentes. Manter `reconcile_only` até existir prova do fim do turno. A retoma interativa pode ativar a sessão e não é uma consulta em leitura.

**RC85 · Seis tarefas durante cinco minutos**. Os seis clientes perderam a ligação após a quinta ronda. O recetor continuou a verificar a identidade de cada tarefa e aceitou 60 amostras e seis resultados Git. A sobreposição medida foi de 306,289 s. Os diários continuam em `reconcile_only`. Nunca repetir um pedido para resolver a falta de confirmação do fim do turno.

**RC84 · Perda da ligação ao cliente**. Seis sessões confirmaram cinco rondas de presença durante pelo menos 153,217 s. O cliente perdeu as seis ligações e o recetor recusou continuar. Não se demonstraram os 300 s nem a execução Git. A variante que separa os comprovativos do trabalho do fim de turno passou localmente. A confirmação de arquivo na interface mantém-se separada.

**RC83 · Seis tarefas simultâneas**. O recetor esperou pelas seis presenças antes de emitir o desafio comum. Os seis recibos Git assinados chegaram até 70,722 s após a primeira tentativa. O arquivo e a reposição da rede foram confirmados. Esta medição cobre um único lote curto.

**RC82 · Duas tarefas simultâneas**. O desafio comum e dois recibos Git assinados confirmaram dois arranques Linux distintos. O segundo recibo chegou 61,738 s após a primeira tentativa. O arquivo e a reposição da rede foram confirmados. Falta medir seis tarefas na mesma rota.

**RC81 · Um recibo pela entrada do Mac**. A VM confirmou o recetor antes do trabalho e entregou o resultado assinado em 155,322 s. O cliente concluiu o turno, a interface confirmou o arquivo e o laboratório recuperou a configuração inicial. Falta repetir com sessões simultâneas na mesma rota.

**RC80 · Seis sessões e nenhum recibo**. Três turnos terminaram com HTTP 404 na presença e os outros três clientes atingiram o limite de cinco minutos. O diagnóstico revisto testa a identidade do recetor antes do trabalho. Essa revisão só passou localmente.

**RC78 · Transporte SSH real**. Entre o Mac e a Linux Box 2, o gestor e a réplica confirmaram um único envio Git e a recuperação do recibo após perda da resposta em 2,320 s. Falta um perfil oficial de tarefa Codex Cloud. A pré-verificação local permite conferir a configuração antes de enviar trabalho.

**RC77 · Trabalho por SSH**. O driver de laboratório executa uma tarefa Git fixa por SSH, sem mensagem ao modelo. O gestor e a réplica recuperaram o recibo após perder a resposta num transporte simulado. Falta o perfil de uma tarefa real. Na imagem privada, a automação do Mac confirmou a inclusão e a remoção do domínio de teste e releu o arquivo da RC76.

**RC76 · Tarefa nova com recolha automática**. Com a imagem privada RC75, um turno de `codex exec --cloud` produziu um recibo Git assinado em 47,069 s. O observador confirmou o turno completo e repetiu a verificação após desligar o recetor. O ensaio exigiu configuração temporária da rede e arquivo na web. Não usou SSH para a VM.

**RC75 · Entrega a partir da VM de preparação**. A OpenAI publicou a imagem privada. Com o terminal web, o executor entregou o recibo Git assinado em 32,946 s. O observador distingue esta origem de uma prova SSH. No ensaio SSH entre o Mac e a Linux Box 2, o Mac recuperou o recibo em 17,477 s após descartar a resposta do executor. Falta comprovar o acesso SSH a uma tarefa Codex nova.

**RC74 · Diagnóstico Git sem turno do modelo**. O lançador experimental usa um programa pré-instalado, um perfil SSH oficial de uma tarefa existente e um recibo HTTPS verificado em Linux. Os testes passaram com transporte SSH simulado. A via ainda exige preparação da tarefa no Desktop e fica separada do adaptador diário.

**RC73 · Duas sessões em simultâneo**. Os pedidos `rc73-a-openai` e `rc73-b-openai` terminaram sem executar o comando. O gestor conservou `receipt_missing` e bloqueou o reenvio. Um novo turno local por sessão, autorizado separadamente e iniciado com `exec resume --cloud`, verificou 31 objetos Git por sessão. A confirmação usou a saída da interface. A auditoria relê essa prova sem contactar a OpenAI.

**RC72 · Retoma após uma hora**. O gestor bloqueia a revisão antecipada com `idle_window_pending`. A retoma do cliente oficial devolveu um segundo resultado Git assinado em 43,65 s desde a tentativa. As duas reservas estão consumidas. Usar a consulta sem reenvio.

**RC71 · Retoma com estado preservado**. O cliente oficial retomou a sessão para um novo trabalho Git. O gestor confirmou a entrega aos 51,91 s desde a tentativa, 59,98 s desde a intenção. Os dois pedidos já foram consumidos. Usar a consulta sem reenvio para reler as decisões.

**RC70 · Entrega assinada confirmada**. O Codex confirmou a instância, executou o diagnóstico Git e entregou o resultado pelo endereço estável do Mac. O gestor verificou o recibo aos 113,51 s e manteve a decisão depois da paragem. Consultar a reserva consumida sem reenviar.

**RC69 · GET inicial recusado**. A VM comunicou HTTP 403 antes de enviar o resultado. O recetor não registou a consulta. O gestor isolado guardou `receipt_missing`. A reserva está consumida. Consultar a decisão do gestor sem repetir o envio.

**RC68 · Recibo por HTTPS**. A CLI candidata fez a revisão e um envio pelo cliente oficial. O turno terminou com uma falha de entrega. Sem recibo assinado, o resultado Git permanece por confirmar. Usar apenas a consulta sem reenvio para uma reserva já consumida.

**RC67 · Trabalho em primeiro plano**. A CLI criou uma tarefa e o modelo executou o diagnóstico Git sem usar relés. A saída só estava disponível nos detalhes da execução da tarefa na web. A conferência deu `receipt_verified` com origem `operator_transcript`.

**RC66 · 25 de dezembro de 2026**. O cliente criou uma tarefa com a imagem correta. O modelo recusou a ligação em segundo plano. A verificação manual no terminal confirmou os executáveis e o teste Git local. O estado final foi `never_enrolled`.

O adaptador `fleet-openai` pode criar e acompanhar uma tarefa Codex Cloud com `codex exec --cloud --env`, sem Chrome. A opção é por destino. Os destinos existentes continuam a usar o Chrome e nenhum dos percursos recorre ao outro quando falha.

**RC65, 25 de dezembro de 2026.** A versão privada publicada mantém a CLI e aceita o arranque do executor mediante autorização assinada da Linux Box 2. A prova na VM de preparação foi local. A tarefa nova da RC66 confirmou a instalação. A disponibilidade continua por medir.

**RC64, 25 de dezembro de 2026.** A imagem candidata pode incluir o executor. O arranque continua a exigir um comando num turno. Na RC63, a CLI 0.177.4 na Linux Box 2 gastou o único turno autorizado sem executar o programa. A sessão foi arquivada e a reserva mantém-se. A recuperação do resultado e o cancelamento só foram testados com um serviço local.

O resultado comprova um turno. `verified:true` com `turn_receipt` dá `task_verified` no Fleet. Não indica que exista um servidor disponível depois do turno. Um perfil com `server: required` continua a ser recusado com `server_turn_scoped` antes de qualquer envio.

## Configurar

Em `~/.config/fleet/openai.json`, fora de qualquer checkout:

```json
{
  "version": 1,
  "defaultTarget": "cli",
  "codex": {"path": "/caminho/absoluto/codex", "version": "0.177.4", "home": "/pasta/privada/codex-lab"},
  "targets": {
    "cli": {
      "client": "codex-cli",
      "envId": "ID_DO_AMBIENTE_GUARDADO",
      "workspace": "ID_DO_WORKSPACE_CHATGPT",
      "user": "ID_DO_UTILIZADOR_CHATGPT",
      "t3Path": "/caminho/na/vm/t3",
      "t3Version": "0.1.16",
      "fetchT3": true,
      "firstTask": "git-roundtrip-v1",
      "recoverTurn": true,
      "turnLimit": 1800
    }
  }
}
```

- `client`, `envId` e `workspace` são obrigatórios em conjunto. `envId` aceita 8 a 128 letras, algarismos, `_` ou `-`. Para ambientes guardados, o checkout RC61 aceita também `OWNER~asenvcfg_ID`, com um proprietário de 1 a 64 caracteres. A RC60.2 instalada ainda recusa o prefixo com `config_invalid`. O nome visível do ambiente não serve e `asenvcfg_base`, o ambiente predefinido da CLI, é recusado. O adaptador passa sempre `--env`, para a CLI nunca deduzir o projeto a partir da pasta.
- `workspace` e `user` são os IDs do workspace e do utilizador do login. [`whoami`](#preparar-a-conta-do-laboratório) mostra-os. Não é preciso abrir `auth.json`.
- `user` e `codex.home` identificam o laboratório e são precisos em qualquer tarefa real. Com `codex.home` e sem `user`, a resposta é `user_unpinned` e nada é enviado. `user` sem `codex.home` dá `codex_home_required`.
- `codex.home` é a pasta com o login próprio do Fleet, em modo 0700, dentro do teu `HOME` e fora de qualquer checkout. `~/.codex`, uma ligação para lá ou uma pasta dentro dela dão `codex_home_shared`. Sem esta chave, a configuração é recusada com `codex_home_required` se existir `~/.codex` ou `CODEX_HOME`, para o login diário nunca ser usado.
- `codex.version` tem de coincidir com `codex --version` e com uma versão revista no código (`REVIEWED`, hoje só a 0.177.4). Outra versão dá `codex_version_unreviewed` antes de qualquer envio. As regras de recuperação dependem da ordem em que esta versão escreve e envia.
- `recoverTurn`, desligado por omissão, autoriza [um seguimento](#recuperar-depois-da-morte-do-cliente) para reaver o resultado quando o cliente morre. Gasta mais um turno.
- `turnLimit` é o tempo máximo do cliente. Aceita qualquer inteiro de 300 a 7200 segundos e a predefinição é 1800. No fim, o turno é interrompido, por isso um turno que deva durar uma hora precisa de mais de 3600. Mudar estas duas opções não invalida as tarefas já enviadas.
- `operator` e os campos do Chrome só são precisos se houver também destinos Chrome.
- `fetchT3`, `sampleHTTP`, `firstTask`, `preserveState`, `resumeInterrupted` e a CLI Fleet da imagem funcionam como no [adaptador](../adapters/openai/README.md#configuração-privada). `environment` e `archiveTask: true` são recusados neste tipo de destino. `modelLabel` só se aplica ao Chrome. Aqui a tarefa usa o modelo que a cloud escolher.

## Preparar a conta do laboratório

O [utilitário de preparação](../scripts/clients/lab.py) trata da pasta, do cliente e da configuração. Só as contas pedem uma pessoa, num terminal. O código pode ser confirmado em qualquer dispositivo.

```sh
umask 077
unset CPA_POOL_KEY
LAB="python3 -IB scripts/clients/lab.py"
$LAB prepare openai      # sem pessoa. Já feito na Linux Box 2
$LAB start openai        # login, ambiente, conta, página de custos e plano. Retoma onde ficou
$LAB plan openai         # conta, quota incluída e referências. Nunca envia
```

`start` junta `login`, `environment`, `configure`, `costs` e `plan`, que também funcionam em separado. Ver o passo a passo. `environment` guarda o ID sem o mostrar, na pasta dedicada. Prepara conversas vazias na cloud, sem turnos.

`prepare`, corrido a partir do checkout, guarda uma cópia do adaptador com a correção do ID em `~/.local/share/fleet-clients/adapters`. Só o utilitário a usa. O Fleet instalado mantém-se e continua a recusar o ID com proprietário até ser atualizado.

O resultado fica em `~/.config/fleet/openai-lab.json`, que o Fleet só lê com `FLEET_OPENAI_CONFIG`. Assim, ninguém gasta o turno reservado com um `create` normal.

**Quota.** `plan` responde `budget_unproven` se a CLI oficial não confirmar uso incluído, ausência de créditos e pelo menos metade de cada janela livre. O adaptador não faz esta verificação. Um `create` direto envia sem ela.

**Compra automática.** O protocolo da CLI 0.177.4 não tem nenhum campo que a indique. `costs` pede a uma pessoa que leia a [página de utilização](https://chatgpt.com/codex/settings/usage) e regista a resposta por dez minutos para essa conta. `plan` mostra-a em `autoPurchase`. `on` bloqueia. `unconfirmed`, `expired` e `not_shown` não bloqueiam `plan`, mas não servem para enviar: o envio exige à parte `autoPurchaseDisabled` na revisão do operador. Desligar a recarga não chega se houver saldo, porque o Codex [pode gastar os créditos existentes](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business). Por isso `credits_available` também bloqueia.

Sem o utilitário, `fleet-openai-cli whoami CLIENTE PASTA` identifica o login e `fleet-openai-cli check` confirma `openai.json`. `whoami` mostra `user`, `workspace`, o nome do workspace e o plano desse login. Compara-os com a conta do laboratório antes de os copiar para `openai.json`. São dados privados. O `envId` vem da escolha em `environment` ou da página do ambiente nessa conta. A CLI não o mostra.

`check [DESTINO]` verifica tudo de uma vez, sem enviar pedidos nem mostrar IDs. Sai com 0 quando a conta está pronta:

```json
{"version": 1, "status": "ok", "checks": {"config": "ok", "client": "ok", "login": "ok", "user": "ok"}, "limits": {"environment": "checked_on_create", "archive": "archive_manual"}, "accountRef": "acct-…", "projectRef": "proj-…"}
```

`limits` lembra o que esta verificação não resolve: o ambiente só é validado ao criar e o arquivo é manual.

## Ensaiar a primeira tarefa Git

**Não usar na RC61.** Este ensaio gastaria o turno reservado para a janela. O mesmo percurso corre sem fornecedor com `lab.py simulate`, em rede isolada.

`create` gasta uma tarefa real. Usa um `requestId` e um `name` novos por ensaio e mantém-nos em todos os passos. A entrada `fleet-openai-cli` só precisa do Python 3.11 ou posterior. Recusa uma configuração que tenha algum destino Chrome. `fleet-openai` aceita os dois tipos e usa o `uv`.

```sh
umask 077
unset CPA_POOL_KEY
fleet_openai() {
  adapters/openai/fleet-openai-cli <<EOF
{"version":1,"provider":"openai","action":"$1","requestId":"cli-1","name":"cli-1","generation":1,
 "port":18900,"externalId":"$2","environmentId":"$3","profile":{"tools":{"git":"required"},"os":"linux"}}
EOF
}
fleet_openai preflight
fleet_openai create
fleet_openai bootstrap UUID
fleet_openai verify UUID ID_DO_T3
fleet_openai destroy UUID ID_DO_T3
```

| Passo | Resposta esperada |
| --- | --- |
| `preflight` | `ok preflight_ready`. Corre `codex --version`, `codex login status` e, com `user`, a [leitura da conta](#identidade-e-prova) |
| `create` | `ok` com `externalId`, o UUID da tarefa. O turno continua em segundo plano |
| `bootstrap` | `ok prepared` com `environmentId` e `bootId`. Com `blocked turn_running`, repetir |
| `verify` | `ok turn_receipt` com `verified:true` |
| `destroy` | `blocked archive_manual`. Arquivar a tarefa na interface web ou com `/archive` na CLI interativa |

`fleet_openai capabilities` mostra as referências e as operações do destino sem iniciar o cliente. `fleet_openai cancel UUID` interrompe o turno.

Pela CLI do Fleet o contrato é o mesmo, mas esta alteração muda o resumo do adaptador. É preciso atualizar o SHA-256 na política privada, ou a chamada termina em `adapter_not_approved`. O Fleet lê o diário em `~/.local/state/fleet/openai/`, por isso não alteres `XDG_STATE_HOME`. O Fleet chama o adaptador com um `PATH` fixo. O `codex` instalado por npm ou Bun precisa de encontrar `node` nesse caminho.

## Comandos executados

```text
codex exec --cloud --env <envId> --json --skip-git-repo-check -c forced_chatgpt_workspace_id="<workspace>" -
codex exec resume --cloud --json --skip-git-repo-check -c forced_chatgpt_workspace_id="<workspace>" <UUID> -
```

O pedido entra completo por stdin. O cliente recebe apenas `HOME`, `CODEX_HOME`, `PATH`, `LANG` e `TMPDIR`. Chaves de API e tokens do ambiente do operador não passam. `codex cloud` não existe na versão 0.177.4. O `resume` usa o ambiente e o modelo guardados na tarefa e recusa `--env`.

**Não copies o `-c` para um `codex exec` sem `--cloud`.** Segundo o código da CLI, se o workspace não coincidir, o percurso local apaga o login guardado. Com `--cloud` e em `login status`, o ensaio local confirmou a recusa com o ficheiro de login intacto.

## Identidade e prova

- **Conta.** A CLI só aceita o login se pertencer ao `workspace` fixado. O adaptador confirma-o antes de cada envio e a CLI volta a verificar ao ligar.
- **Utilizador.** Com `user`, o adaptador lança também `codex app-server` e faz um único pedido `account/read`, em cada `preflight`, criação e seguimento. O ChatGPT confirma o workspace com a credencial guardada e o ID do utilizador vem do login. Não abre conversas nem gasta turnos. Outro utilizador dá `blocked codex_account_mismatch` sem enviar nada. A CLI não repete a verificação do utilizador ao ligar, por isso não troques o login dessa pasta durante um envio.
- **Referências.** `accountRef` e `projectRef` são resumos do `workspace`, com o `user` se estiver fixado, e do `envId`. Acrescentar `user` muda o `accountRef` a aprovar no gestor. Permitem comparar a conta e o projeto sem divulgar os IDs. `capabilities` devolve-as e o diário grava-as antes do envio.
- **Aprovação no gestor.** Em `providers.openai.supports`, acrescenta `account:<accountRef>` e `project:<projectRef>`. Uma prova de outra conta ou projeto dá `uncertain account_mismatch`, sem sucesso nem fecho. O gestor só compara depois do turno. Antes do envio, a proteção é o ID fixado em `openai.json`.
- **Projeto.** A CLI não lista nem descreve ambientes sem terminal. Segundo o código, o `envId` segue na preparação da conversa, antes do pedido. Se a conta não o tiver, espera-se `client_not_submitted`, por confirmar com o serviço real. Para confirmar que o ID corresponde à imagem do Fleet, define `fleetPath`, `fleetSha256` e `fleetProfile`. A VM verifica o executável durante o turno.
- **Tarefa.** O UUID vem do evento `thread.started` do cliente lançado para este pedido. Um UUID indicado por fora só é aceite se for esse.
- **Resultado.** Exige um único `turn.completed` e uma única linha `FLEET_PREP` com o nonce do pedido. O adaptador recalcula o blob Git a partir do nonce, do nome e da geração.
- **Origem do recibo.** O diário guarda `turn.receipt`. `message` é a resposta do modelo e o caso esperado, porque a 0.177.4 descarta a saída dos comandos cloud. `reread` indica que veio do seguimento. `command` fica reservado para uma versão que a inclua. Guarda também os tokens. O custo em dinheiro não é conhecido.

O recibo é uma declaração da VM transmitida pelo modelo, sem atestação. `verify` relê o registo local do turno e não volta a contactar a tarefa.

## Recuperar depois da morte do cliente

O registo do resultado é o fluxo JSON do cliente que fez o envio. O adaptador lança esse cliente separado de si, sob um [processo de vigilância](../adapters/openai/fleet_openai/supervise.py) próprio, e guarda o fluxo em `~/.local/state/fleet/openai/cli/<nonce>.jsonl`, com modo 0600. O cliente sobrevive à morte do adaptador. O mesmo nonce nunca lança dois clientes.

A 0.177.4 escreve `thread.started` **antes** de submeter o pedido. Um registo vazio de um cliente terminado prova que nada foi enviado. A partir daí o trabalho pode ter começado e nunca é reenviado.

| Momento da morte | O que se sabe | Resposta | Passo seguinte |
| --- | --- | --- | --- |
| Adaptador, com o cliente vivo | O cliente continua | `lookup` ou `create` devolve o UUID original | Continuar com `bootstrap` |
| Cliente, antes de `thread.started` | Nada foi enviado | `blocked client_not_submitted` ou o motivo da recusa | Repetir `create`, que usa um nonce novo |
| Cliente, entre `thread.started` e a primeira atividade | A submissão é incerta | `uncertain submission_unconfirmed` | Seguimento, com `recoverTurn` |
| Cliente, com o turno em curso | O turno pode continuar na cloud | `uncertain client_lost` | Seguimento, com `recoverTurn` |
| Seguimento, antes de enviar | Nada foi enviado | `blocked` com o motivo | Repetir `bootstrap` |
| Seguimento, depois de enviar | A leitura é incerta | `uncertain client_lost` | Abrir a tarefa. Não há segundo seguimento |
| Registo apagado | Nada se pode provar | `uncertain create_unconfirmed` ou `client_lost` | Abrir a tarefa |

Com `recoverTurn`, `bootstrap` retoma o mesmo UUID e pede só a linha já impressa. O pedido proíbe comandos e não contém o script nem o nonce que a resposta tem de trazer. Se a tarefa não tiver essa linha, o resultado é `failed preparation_missing` e o trabalho não é repetido. O cumprimento da proibição depende do agente e está por ensaiar.

Enquanto o turno original estiver ativo, a CLI recusa a retoma sem submeter. O adaptador devolve `blocked turn_running` e o Fleet volta a tentar até ao prazo de `--wait`. Se o turno esperar por uma autorização, dá `blocked approval_required`.

Outras respostas:

| Situação | Resposta | Repetir `create` |
| --- | --- | --- |
| CLI ausente, outra versão ou login recusado antes do envio | `blocked codex_unavailable`, `codex_version_mismatch` ou `codex_login_required` | Pode enviar |
| Credencial expirada ou conta não suportada, com a mensagem exata da CLI | `blocked codex_login_expired` ou `codex_account_unsupported` | Pode enviar, com nonce novo |
| Saída que não corresponde ao formato | `uncertain client_output_invalid` | Não envia |
| A CLI indica que esta tarefa está arquivada | `failed task_archived`. O resultado perdeu-se. `destroy` e `check_archive` passam a `ok archived` | Não envia |
| Turno falhou, foi cancelado ou excedeu `turnLimit` | `failed turn_failed`, `turn_cancelled` ou `turn_timeout` | Não envia |

`codex_login_required` cobre a falta de login, o login noutro workspace e, com `user`, uma renovação recusada. Repete o login na pasta dedicada. `codex_account_unreadable` indica que o ChatGPT não respondeu ou já não reconhece o workspace. Em ambos os casos nada foi enviado e o mesmo pedido pode ser repetido.

**Credencial expirada.** A leitura da conta renova-a sem intervenção antes do envio, na pasta dedicada. Se a CLI ainda recusar com `codex_login_expired`, repete o login nessa pasta.

Conserva a pasta `cli/`. Sem ela, uma tarefa enviada fica incerta. Um cliente que falhe antes do envio pode deixar uma conversa vazia preparada na cloud, sem trabalho.

## Cancelar

`cancel` pede ao processo de vigilância um `SIGINT` ao cliente. Segundo o código, a CLI pede a interrupção do turno e sai com código 1 quando a cloud confirma o fim. Só essa saída, sem linha `Error:`, conta como cancelamento.

| Resposta | Significado |
| --- | --- |
| `ok cancelled` | O turno terminou por interrupção. `bootstrap` passa a dar `failed turn_cancelled` |
| `ok turn_ended` | O turno já tinha terminado. O resultado mantém-se |
| `uncertain cancel_unconfirmed` | A interrupção foi pedida e o cliente ainda não terminou |
| `blocked cancel_unavailable` | Já não há cliente ou vigilância que transporte o pedido, ou o cliente não terminou de forma ordeira. O turno pode continuar |

Um cliente que ignore a interrupção durante 60 segundos é terminado. O adaptador só envia sinais ao processo que lançou. Se um serviço systemd lançar o adaptador, parar a unidade pode terminar o cliente e deixar `client_lost`.

## O que cada operação permite

| Operação | Suporte pela CLI oficial sem browser |
| --- | --- |
| Criar, localizar, obter o resultado e retomar pelo UUID | Automático |
| Confirmar o utilizador e o workspace e renovar o login | Automático com `user` e `codex.home` |
| Reaver o resultado depois de perder o cliente | Automático com `recoverTurn`, ao custo de um turno |
| Recuperar o T3 (`recover`) | Só com `preserveState: true`. Usa `exec resume` uma vez por pedido, com as [regras existentes](../adapters/openai/README.md#recuperação-pela-cli). Não é compatível com `firstTask`. Sem a opção, `blocked recover_unsupported` |
| Cancelar | Enquanto o cliente original viver nesta máquina |
| Cancelar sem esse cliente, ler uma tarefa sem gastar um turno, listar tarefas ou ambientes | Só com uma pessoa num terminal (`codex resume --cloud UUID`, `codex agents --cloud`) |
| Arquivar (`destroy`) | Só com uma pessoa, na CLI interativa ou na web. O adaptador devolve `blocked archive_manual`. Só passa a `ok archived` se um seguimento encontrar a tarefa arquivada, porque a CLI não tem uma leitura do arquivo sem enviar um pedido. Com `preserveState`, para primeiro o T3 e remove a pasta com um `resume`. Com o turno ativo, `blocked turn_running` |
| Acordar (`wake`) | `blocked wake_unsupported` |
| Saída dos comandos, custo e libertação do recurso | Indisponível. A reserva mantém-se |
| Servidor disponível entre turnos | Sem prova |

`codex archive` recusa `--cloud`, também no código da 0.180.0 e da 0.181.0-alpha.19. O adaptador não simula um terminal para contornar esta falta, como no [percurso Anthropic](anthropic-cli.md), nem chama diretamente o serviço da OpenAI.

## O que bloqueia o ensaio real

A RC63 confirmou o envio pela CLI sem Chrome. A janela de uma hora ficou por iniciar. A RC64 exige registo nos dois relés e trabalho assinado antes de abrir a janela.

| Condição | Estado | Para desbloquear |
| --- | --- | --- |
| Conta | Login dedicado confirmado na Linux Box 2 com `survey` e `whoami`. O cliente identificou o utilizador e o workspace | Manter este perfil e voltar a verificar a identidade antes do envio |
| Projeto | A RC63 usou o ambiente privado e os dois destinos temporários já foram retirados | Confirmar a imagem e a lista de rede antes de outra prova |
| Envio da janela | O envio único da RC61 já foi usado | Preservar a reserva. Um novo ensaio exige um orçamento e uma reserva próprios |
| Despesa | A CLI não informa se a compra automática está ligada | Correr `lab.py costs openai` e `lab.py plan openai` imediatamente antes do envio |
| Fecho | Nenhum comando sem terminal arquiva uma tarefa cloud ou confirma que está arquivada | Bernardo arquiva no fim, como abaixo, ou autoriza o adaptador a conduzir a CLI interativa num pseudoterminal |

Com mais turnos autorizados, uma tarefa com `firstTask` provaria o cliente e, com `recoverTurn`, matar o cliente depois de `turn.started` provaria a recuperação, ao custo de um segundo turno. Para arquivar, abre `CODEX_HOME=~/.config/fleet/codex-lab codex resume --cloud UUID` e usa `/archive`.

## Testes

```sh
python3 -B -m unittest discover -s adapters/openai/tests
```

[test_cloudcli.py](../adapters/openai/tests/test_cloudcli.py) lança processos reais com uma [CLI falsa](../adapters/openai/tests/fake_codex.py) cuja parte cloud sobrevive ao cliente e conta as execuções do script. O browser está substituído por uma função que falha se for chamada. [cloud_turn_cli_test.go](../internal/control/cloud_turn_cli_test.go) repete a recuperação e o cancelamento a partir do gestor. [test_identity.py](../adapters/openai/tests/test_identity.py) prova que uma conta errada ou ilegível não recebe nada. O ensaio da identidade usa a CLI verdadeira com um login inventado. O ensaio da RC56 confirma as recusas sem rede. O ensaio da RC60 corre todo o percurso com a CLI verdadeira contra um serviço local.

Por confirmar com uma tarefa real. A RC60 mostrou o comportamento do cliente em cada ponto, mas não o do serviço:

1. O formato do `envId`, a recusa de um ambiente alheio antes do envio e a aceitação do UUID devolvido por `thread.started`.
2. Se o turno termina com o T3 dentro dos 160 segundos pedidos ao agente e quanto demora o arranque.
3. Se o turno continua depois de o cliente morrer e se o agente responde ao seguimento sem executar comandos.
4. Se `SIGINT` interrompe o turno e quanto demora a confirmação.

As regras acima foram lidas no código da versão 0.177.4: [envio](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/exec/src/remote.rs), [fim e interrupção](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/exec/src/lib.rs), [leitura da conta](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/app-server/src/request_processors/account_processor/workspace_routing.rs), [preparação com `envId`](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/cloud-client/src/prewarm.rs), [eventos cloud](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/app-server-client/src/cloud_backend/events.rs) e [operações cloud](https://github.com/openai/codex/blob/rust-v0.177.4/codex-rs/app-server-client/src/cloud_backend/requests.rs).
