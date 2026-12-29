# Provisionamento a partir de um perfil

## Recuperação do perfil pilot na Anthropic

O [controlador de recuperação](../scripts/receipt/provision.py) é uma opção de `fleet provision` para uma geração descartável e uma tarefa `git-roundtrip-v1`. Usa a distribuição privada instalada, a configuração da Anthropic com canal, um árbitro, uma reserva Linux e um ou dois túneis HTTPS temporários. A política habitual de `wired` mantém o mesmo comportamento. Para este percurso, indicar em `RC34_WIRED_POLICY` um ficheiro separado, absoluto e privado, fora do checkout.

```json
{
  "version": 1,
  "state": "/caminho/privado/curto",
  "package": {
    "path": "/caminho/da/versao/instalada",
    "manifestSha256": "SHA256_DO_MANIFESTO"
  },
  "anthropic": "/caminho/privado/anthropic.json",
  "receiptRecovery": {
    "task": "git-roundtrip-v1",
    "authority": "linux-box-1",
    "reserve": "linux-box-2",
    "linux": {"path": "/caminho/fleet-linux-amd64", "sha256": "SHA256_DO_EXECUTAVEL"},
    "openssl": {"path": "/caminho/openssl", "sha256": "SHA256_DO_EXECUTAVEL"}
  }
}
```

Usar uma pasta de estado local com modo 0700. O adaptador precisa do Chrome autenticado no Mac. O auxiliar de abertura e arquivo precisa de `uv` com `mcp==1.30.0` disponível em cache. A distribuição contém os auxiliares e verifica o executável Linux indicado pelo operador antes de o enviar. O operador precisa de autorizar o endereço público temporário, que só recebe mensagens autenticadas desta geração. A VM nunca recebe credenciais de contas.

**Escolher as máquinas.** Desde `0.2.0-rc53.4`, o operador escolhe o par em `receiptRecovery` antes de iniciar cada geração. Para usar o Mac e a Linux Box 2, substituir os campos correspondentes do exemplo e acrescentar as opções seguintes.

```json
{
  "authority": "macbook",
  "reserve": "linux-box-2",
  "secondaryClose": true,
  "authorityReceipt": true,
  "recoverStop": true,
  "onReservationLoss": "cancel"
}
```

- O árbitro (`authority`) aceita `macbook`, `linux-box-1` ou `linux-box-2`. A reserva (`reserve`) aceita qualquer das duas Linux Boxes. São obrigatórios dois nomes e dois endereços Tailscale distintos. A política não aceita outros destinos SSH nem muda de máquina durante a geração.
- O Mac exige Apple Silicon, sessão gráfica local, `authorityReceipt` e `secondaryClose`. O supervisor temporário usa `launchd` sem reinício automático e com limite de 1 350 s. A CLI confirma a identidade local pelo Agent Home e usa o endereço privado da Tailscale. O controlador e o árbitro partilham a máquina e o disco. O injetor de falhas de SSH `holdPreparationReplies` exige dois destinos Linux.
- Cada Linux Box usa SSH com a chave de anfitrião conhecida, admissão local pelo Fleet e uma unidade temporária de utilizador. A reserva recebe o executável Linux amd64 fixado pela política.

1. Correr `fleet provision preflight`. Verifica o plano, os ficheiros locais e os papéis escolhidos. A ligação às máquinas e a admissão ocorrem em `run`.
2. Escolher um identificador novo de dez caracteres hexadecimais minúsculos. Correr `fleet provision run RUN`. O primeiro passo termina em `domain_confirmation_required` antes de criar a VM. Ler `state/RUN/endpoint`. Por defeito contém uma string JSON. Com `secondaryClose: true`, contém uma lista de dois endereços HTTPS distintos, primeiro o principal e depois o secundário. Acrescentar apenas os respetivos domínios ao ambiente de teste autorizado. Depois de confirmar a configuração, guardar os URL completos em `state/RUN/allowed`, um por linha, sem aspas e pela mesma ordem, com modo 0600.
3. Retomar com `fleet provision run RUN`. O gestor cria e verifica a geração, prepara a consulta autenticada, replica a admissão e entrega uma única tarefa. Após a entrega, a reserva verifica a prova e fecha a geração. O controlador consulta as duas máquinas antes do arquivo, salvo com `authorityReceipt: true`, que dispensa a reserva após a entrega da prova ao árbitro.
4. Se houver interrupção, consultar `fleet provision status RUN`. Depois de `delivery` a CLI não volta a submeter o trabalho. `receipt_pending` indica que falta confirmar o resultado. Em `close_pending`, a tarefa terminou e ainda falta comprovar o fecho. Em `archive_pending`, usar `fleet provision close RUN`. Repetir `close` após `closed` só lê a prova local. Consultar o resultado com `fleet provision job status rc32-RUN-job1`. Os logs do trabalho não atravessam o canal.
5. Repor e verificar os domínios anteriores no ambiente da Anthropic. A CLI não altera a lista de rede do fornecedor. Uma sessão arquivada mantém `release: unproven`.

A reserva mantém o túnel e o socket de escuta num supervisor separado. Antes de transmitir a ordem de paragem, o processo da reserva grava o resultado Git, o estado de fecho e uma chave exclusiva para a confirmação. Se o processo morrer nesta janela, o supervisor inicia uma única vez um leitor para o mesmo recibo. O leitor consome o ficheiro de retoma e usa apenas o tempo restante dos 50 segundos originais. A perda do supervisor ou do túnel fica fora desta recuperação.

Em `close_pending`, consultar `provision job status`. Quando o resultado e a decisão do árbitro coincidem, a CLI mostra `succeeded` com `receiptVerified: true` e `closeConfirmed: false`. Uma ordem que não chegou à VM também pode produzir este estado. A CLI não repete a ordem, não presume que o T3 parou e não arquiva a sessão. Conservar as provas e investigar a geração original.

Para tolerar a perda simultânea do supervisor e do túnel principal, definir `receiptRecovery.secondaryClose: true` antes de criar a geração. O árbitro prepara o segundo túnel com uma chave própria. Por omissão, a VM só o usa para confirmar a paragem. Se o primeiro caminho falhar, a VM alterna os dois caminhos com desafios novos. A prova de fecho indica `closeRoute: secondary` ou `primary`. A via secundária mantém-se disponível até à confirmação por essa via ou até ao fim da janela de 50 segundos. Mesmo com sucesso pela via principal, o arquivo aguarda que a janela termine. Se a consulta terminar entretanto, voltar a consultar `status`.

Para reconciliar o trabalho e arquivar sem contactar a reserva, ativar também `receiptRecovery.authorityReceipt: true`. Esta opção exige `secondaryClose: true` e uma nova geração. A origem guarda os resumos da admissão antes de transmitir a autorização ao executor. O árbitro guarda a prova completa antes de permitir a paragem. A VM confirma ao árbitro mesmo quando o primeiro caminho responde. A reserva remove a sua própria pasta após o fecho normal ou o corte controlado.

**Recuperar a resposta à reserva de um bilhete.** Na versão privada do RC53, configurar `receiptRecovery.onReservationLoss` com `recoverStop`, `authorityReceipt` e `secondaryClose` ativos. A política aplica-se a uma geração nova. A consulta é automática enquanto a chamada original ainda detém o bilhete. Omitir a opção mantém o comportamento anterior.

**Perda do processo original.** O [RC54](rc54-receipt.md) acrescenta `receiptRecovery.cancelOrphan`. Uma reserva sem consumo pode ser cancelada pelo árbitro. Se já houve consumo e falta a prova do resultado, a geração fica em quarentena. Esta opção foi ensaiada em isolamento.

- `resume` permite continuar uma reserva comprovada. A autorização de envio continua a exigir o consumo único do bilhete original.
- `cancel` pede ao árbitro que cancele a reserva se o bilhete ainda não foi consumido. A confirmação de cancelamento fica em `cancellationVerified`. O trabalho fica `cancelled`, sem código de saída, com `receiptVerified: false`. Só a confirmação autenticada da paragem da VM permite arquivar a sessão.

Esta opção trata a perda da resposta a `reserve`. Não repetir `consume`, nem criar outro pedido para contornar uma resposta incerta. Com o bilhete consumido, identidade divergente ou prova ausente, preservar o estado e consultar a execução original. A opção de laboratório `dropReservationReply: true` provoca a perda após a gravação. Omiti-la em operação normal.

**Recuperar uma ordem de paragem perdida.** Na distribuição privada do RC51, acrescentar `recoverStop: true` a `receiptRecovery`, com `secondaryClose` e `authorityReceipt` ativos. Usar uma execução nova. O árbitro guarda a ordem assinada com a prova do trabalho antes de responder à reserva. Se perder a resposta principal depois de obter o resultado, a VM pode consultar essa ordem pela via secundária. Esta via só devolve a decisão registada para o recibo e o resultado originais. A janela de 50 segundos não é renovada. Manter os relógios das três máquinas sincronizados.

O campo `decisionRoute` identifica onde a VM recebeu a ordem. `closeRoute` identifica onde a paragem foi confirmada. O arquivo exige uma confirmação recebida a tempo, vinculada à decisão e à auditoria. É possível arquivar mais tarde. A origem guarda `stop.verifier` na pasta privada da execução até ao fecho. Com resultado válido mas sem prova da paragem, consultar `fleet provision job status ID` e preservar a execução em `close_pending`. Não repetir a tarefa ou a paragem para obter uma nova confirmação.

Desde `0.2.0-rc51.2`, se a reserva sobreviver à perda da resposta, pode ficar à escuta até ao fim do prazo original. Sem confirmação local, regista `primary_ack_expired` e liberta os recursos. Este evento não comprova a paragem. Só o árbitro pode confirmar o fecho à origem.

**Simular perda de mensagens com os dois serviços ativos.** O RC52 acrescenta `receiptRecovery.lossScenario` para uso exclusivo no laboratório. Omitir esta chave em operação normal. Exige `recoverStop`, `authorityReceipt` e `secondaryClose`. Usar uma geração independente por cenário, sem os cortes da reserva nem `holdPreparationReplies`.

- `secondary-reply` descarta a resposta principal e a primeira resposta à consulta da decisão no árbitro.
- `secondary-ack` descarta a resposta principal e a primeira confirmação autenticada no árbitro. Só este cenário admite uma confirmação selada com `ackAttempts: 2`.
- `both-acks` entrega a ordem principal e descarta as confirmações nas duas vias até ao fim do prazo. Se o recibo for válido, `provision job status` conserva o resultado em `close_pending`. Não repetir a tarefa nem forçar o arquivo.

Cada descarte ocorre depois de validar a mensagem e consumir o desafio. Após parar o T3 a VM só volta a enviar confirmações, com novos desafios e dentro do prazo original. A expiração dos recetores e a ausência dos processos não substituem a confirmação guardada pelo árbitro.

No laboratório, combinar `recoverStop` e `crashPrimary` com **uma** das opções seguintes. `cutBeforeDelivery` interrompe a reserva antes de escrever a resposta HTTP. `loseDeliveryNotice` descarta o aviso autenticado antes de registar a receção e interrompe a reserva. Ambas excluem `cutOnDelivery`. A recuperação da ordem não é compatível com o injetor `crashAfterClose`.

Neste modo, `proofSource` identifica o árbitro escolhido e `closeRoute` deve ser `secondary` para arquivar. A CLI precisa dos dados de origem e da prova do árbitro até confirmar o arquivo. Com recibo válido e confirmação ausente mantém `close_pending`. Se a admissão, o resultado ou o resumo da auditoria divergirem, preservar a prova original e investigar. A CLI não recorre a uma cópia da reserva para preencher lacunas. Ver o ensaio RC46.

Com `authorityReceipt: true`, o supervisor do árbitro mantém o túnel e o socket HTTPS local. Se o processo do árbitro morrer após gravar a prova e preparar a confirmação, o supervisor pode lançar uma única vez um leitor para o recibo original. O leitor usa o prazo monotónico já iniciado, verifica o estado em disco e recebe a confirmação da VM. Sem estado válido ou com prazo esgotado, consultar `status` e manter o arquivo bloqueado. Não voltar a criar a geração nem alterar o prazo.

Desde a distribuição privada `0.2.0-rc48.2`, a CLI aguarda até 480 segundos pela admissão do árbitro supervisionado e, depois, até 390 segundos pela porta. A abertura do canal exige a resposta de lançamento com o marcador desta execução e uma mensagem autenticada da VM na reserva. Se o fornecedor pedir esclarecimentos, consultar a sessão original e as marcas de entrega antes de intervir. Um pedido enviado não prova que o processo arrancou. Não repetir o lançamento se o resultado for incerto.

Com `authorityReceipt: true`, a distribuição privada `0.2.0-rc49.1` permite retomar a preparação com `fleet provision run RUN`. Usar a mesma instalação, política, pasta de estado e execução depois de confirmar que a chamada anterior terminou. Consultar primeiro `fleet provision status RUN`.

- Em `staging`, a CLI verifica o endereço de cada máquina, a unidade ativa e o resumo da configuração enviada. A marca privada `stage-private` guarda as chaves temporárias do ensaio com modo 0600. A CLI apaga-a depois de guardar os endereços dos túneis. Uma unidade prevista mas ausente, uma identidade diferente ou um registo incompleto bloqueiam o avanço. Não apagar as marcas para forçar novo arranque.
- Em `channel_pending`, a CLI já registou a intenção de abrir o canal. A retoma confere os destinos, as chaves, a sessão, o ambiente T3, o arranque da VM e a geração. Aguarda a mensagem autenticada da reserva sem repetir a criação, o pedido de chave ou o lançamento. Se o fornecedor pedir esclarecimentos, intervir apenas na sessão original. Se a intenção ficou gravada antes do envio e o canal nunca arrancou, a CLI conserva o bloqueio.
- Depois da entrega, seguir o passo 4. A prova RC49 distingue a execução na cloud dos testes locais de retoma.

Desde `0.2.0-rc53.5`, se a última observação da máquina tiver mais de quatro minutos na abertura do canal, o piloto pede outra verificação da mesma geração antes de iniciar a transferência da réplica. Esta verificação pode consumir um turno adicional. Uma verificação pendente bloqueia nova tentativa. A margem de um minuto reduz o risco de expiração durante a preparação. O gestor continua a recusar uma observação com mais de cinco minutos. Em `dispatch_unconfirmed`, preservar a geração e comparar os dois diários, a tabela de bilhetes e o estado na VM. Não apagar `delivery` nem repetir a submissão.

Se a reserva perder a resposta à entrega da prova, consulta uma vez a decisão gravada pelo árbitro. O supervisor mantém uma porta privada separada na rede Tailscale, acessível à reserva com uma chave própria. A resposta só permite avançar se corresponder à prova completa e ao bilhete originais. A consulta não repete o pedido de gravação. Se falhar, preservar os registos e investigar a sessão sem reenviar a tarefa ou a paragem.

A opção de laboratório `holdPreparationReplies: true` exige `authorityReceipt: true` e destina-se exclusivamente ao injetor RC50. Cada auxiliar SSH retém o resultado durante dez segundos após arrancar a unidade. O auxiliar do browser termina a sessão de controlo do Chrome depois de enviar o pedido de canal, sem aguardar a resposta textual. Também retém o resultado durante dez segundos. Se o controlador sobreviver, os auxiliares devolvem uma falha deliberada. Em operação normal omitir esta opção. A confirmação autenticada da reserva continua obrigatória.

Há três opções booleanas de teste mutuamente exclusivas em `receiptRecovery`. Todas suspendem as consultas do controlador durante 35 segundos após a entrega.

- `dropFirstClose` recusa a primeira confirmação autenticada com HTTP 503. A VM volta a confirmar com um desafio novo.
- `crashAfterClose` termina o processo da reserva com SIGKILL depois de escrever a ordem HTTP de paragem. O ensaio RC44 verifica o reinício e a confirmação por outro processo.
- `crashPrimary` exige `secondaryClose: true`. Termina o grupo de processos dedicado à prova na máquina de reserva, incluindo o supervisor, a reserva e o túnel principal, após a resposta HTTP com a ordem de paragem. Ver o ensaio RC45.

No RC50, `cutOnDelivery: true` adia esse corte até a reserva validar um aviso da VM de que recebeu a ordem. Exige `crashPrimary: true` e `authorityReceipt: true`. A VM envia o aviso uma única vez antes de parar o T3. A reserva verifica a assinatura, o identificador do recibo, o nonce da consulta original e o prazo. Só o aviso correspondente à ordem pendente pode provocar o corte. O aviso não autoriza o arquivo. É preciso obter também a confirmação autenticada de paragem. Omitir as opções de injeção de falhas em uso normal.

A opção adicional de teste `crashAuthority: true` exige `authorityReceipt: true` e pode combinar-se com `crashPrimary`. Termina o árbitro por SIGKILL depois de transmitir a prova gravada à reserva e antes de abrir o recetor da confirmação. Também suspende as consultas da origem durante 35 segundos. Ver o ensaio RC47.

Para interromper o árbitro **antes** da resposta, usar `crashBeforeReply: true` em vez de `crashAuthority`. As duas opções são mutuamente exclusivas, exigem `authorityReceipt: true` e permitem combinar o corte com `crashPrimary`. A consulta da decisão também está disponível sem injeção de falhas. Ver o ensaio RC48.

**RC35 · Retoma do perfil completo.** Na Anthropic, usar [`fleet provision`](cloud-bootstrap.md) a partir da distribuição fixada pelo operador. A CLI usa o gestor da geração para executar a primeira tarefa Git. Para o percurso anterior e a prova no Codex, ver RC33.

**RC33 · Da política à primeira tarefa.** O [controlador](../scripts/rc33_provision.py) junta os percursos do RC28 e do [RC32](cloud-bootstrap.md) num comando por fornecedor. Verifica a configuração sem custos, cria uma geração, executa a tarefa autorizada e fecha com reconciliação. O ciclo real no Codex passou com o controlador no Ryzen e o Chrome no Mac. [Utilização](#da-política-à-primeira-tarefa--rc33) · Testes offline

**RC31 · Perfil completo na Anthropic.** Uma VM criada pela CLI atingiu `ready` com os quatro requisitos de `wired` no mesmo arranque. A preparação da rede e do vínculo de leitura foi assistida. O catálogo Work passou por um intermediário temporário no Mac. A [renovação automática](renewal.md) exige configuração própria.

[Operação](operations.md) · [Aceitação](acceptance.md) · [Trabalho](workloads.md) · [Integrações](../adapters/integrations/README.md)

**RC30 · Instalação e autorização temporária.** O [verificador](../adapters/integrations/README.md#instalação-a-partir-da-distribuição) passa a instalar o Agent Home numa VM sem `~/.agents` a partir de uma distribuição Git aprovada pelo operador e fixada a um commit. Também prova o CPA com uma [autorização limitada](../adapters/integrations/README.md#cpa-por-autorização-limitada) emitida para a geração, sem copiar a chave do pool. As duas funções são opcionais e recusam-se quando falta configuração. A prova isolada confirmou o catálogo real do CPA Work, a repetição sem nova emissão e a recusa após revogação. O [perfil de laboratório](../examples/provision.yaml) `isolated` omite Tailscale. Não o usar para aprovar `wired`.

**RC29 · Prova parcial na Anthropic.** O nó efémero respondeu via DERP e o cliente T3 isolado leu o destino por MCP com OAuth. Usar o nome MagicDNS confirmado do nó para a ligação. O T3 0.1.17 recusou HTTP no endereço numérico. A imagem não traz o Agent Home nem o Tailscale. A auditoria dos computadores pessoais validou o perfil Claude Work separadamente. A leitura MCP requer uma credencial adequada ao MCP.

**Primeira tarefa real no RC28.** A CLI e os adaptadores chegaram à primeira tarefa Git e ao arquivo nos perfis `pilot` e `openai-task`. O controlador emitiu uma autorização temporária de computação depois de verificar a identidade Anthropic. No Codex a tarefa correu dentro do turno. A [fila privada](transport.md) ficou no Mac.

**RC30 · Perfil `wired` em Linux.** O verificador recebeu o perfil resolvido pela CLI, instalou a distribuição mínima e comprovou os quatro requisitos entre dois ambientes descartáveis no Mac e na Linux Box 2. A inferência real usou uma autorização do intermediário de laboratório. A criação e a libertação de uma VM pelo fornecedor ficam por provar neste percurso.

**Criação com `wired` em simulação.** Um único `fleet create` leva um perfil até uma máquina `ready`, com os dois lados verificados: a VM pelo adaptador do fornecedor e o lado do operador pelo verificador de integrações. Os bloqueios conhecidos aparecem antes de existir sessão, tarefa ou custo. A prova conjunta de Agent Home, Tailscale, CPA e Desktop usou serviços simulados.

```sh
bin/fleet create anthropic --name vm-a --profile wired --file examples/provision.yaml --request-id a1
bin/fleet operation resume a1      # depois de corrigir um bloqueio, com o mesmo ID
```

## Da política à primeira tarefa · RC33

```sh
unset CPA_POOL_KEY
umask 077
export RC33_PROVISION_POLICY=/caminho/absoluto/policy.json
RUN=$(openssl rand -hex 5)
python3 -B scripts/rc33_provision.py preflight               # os dois fornecedores, sem custos
python3 -B scripts/rc33_provision.py run anthropic "$RUN"    # cria, verifica e executa a tarefa, ou retoma
python3 -B scripts/rc33_provision.py status anthropic "$RUN"
python3 -B scripts/rc33_provision.py close anthropic "$RUN"  # repetível
python3 -B scripts/rc33_provision.py run openai "$RUN" --close
```

| | Anthropic | OpenAI |
| --- | --- | --- |
| Perfis | `pilot`, ou `wired` pelo controlador RC32 | `openai-task` |
| Primeira tarefa | Depois da verificação, noutro turno da mesma sessão | Dentro do turno que prepara a tarefa Codex |
| Depois da tarefa | O servidor T3 continua na sessão até ao `close`, dentro dos limites da plataforma | Nada fica disponível. Só falta arquivar |
| `server` no resultado | `scope: session`, `usable: true` até começar o fecho | `scope: turn`, `usable: false` |
| Turnos sem repetições | `pilot` 4 + 1 no fecho. `wired` 6 + 2 | 1 |

`plan`, `preflight` e `status` não contactam fornecedores nem consomem turnos. `preflight` planeia numa pasta temporária e apaga-a. Com `--adapters` corre também a verificação de leitura do adaptador, que pergunta ao relé local pelo Chrome e pode descarregar o SDK MCP fixado. `run` consome turnos reais da conta, mesmo com `costCents` 0.

### Política privada

Ficheiro absoluto, fora do checkout e com modo `0600`. Não contém credenciais. Chaves desconhecidas são recusadas. Basta um dos fornecedores.

```json
{
  "version": 1,
  "task": "git-roundtrip-v1",
  "fleet": {"path": "/Users/…/bin/fleet", "sha256": "<64 hex>"},
  "anthropic": {"profile": "pilot", "config": "/Users/…/lab/anthropic.json", "costCents": 0},
  "openai": {"config": "/Users/…/lab/openai.json", "costCents": 0, "restoreLocation": "Default environment"}
}
```

- `task` autoriza a única tarefa que os adaptadores aceitam. Sem ela tudo é recusado com `task_not_authorized`.
- `config` segue o formato privado de cada [adaptador](../adapters/anthropic/README.md#configuração-privada), com `firstTask` no destino. A Anthropic exige também `image` e a OpenAI `defaultTarget` e `archiveTask`.
- Com `"profile": "wired"`, `config` dá lugar a `lab`, o caminho da [política RC32](cloud-bootstrap.md#política-privada). As ferramentas fixadas são conferidas antes de existir sessão.
- `restoreLocation` autoriza a mudança de **Location** no ChatGPT para o ambiente do destino e indica o que repor. Sem a chave, o ambiente já tem de estar selecionado.
- Só `costCents` 0 é aceite. O operador declara assim que a subscrição não cobra por execução.

### Resultado

Uma única linha JSON com `status`, `reason`, `phase`, `identity`, `server`, `task`, `release`, `warnings`, `next` e `home`, o HOME privado da CLI. Os códigos de saída são os da CLI: 0 concluído, 2 argumentos inválidos, 3 `blocked`, 4 `failed`, 5 `uncertain`. Um processo que integre este comando deve decidir por `phase`, `release` e `next`. Um `blocked` pode deixar uma sessão aberta.

| `release` | Significado |
| --- | --- |
| `none_created` | O diário do adaptador prova que nenhuma mensagem foi enviada |
| `pending` | Pode existir uma sessão ou tarefa. O fecho ainda não terminou |
| `unproven` | Arquivo confirmado na página do fornecedor. **Não há prova de que a VM foi libertada** |
| `operator_observed` | Uma pessoa confirmou no fornecedor que nada ficou. É uma observação, não um recibo |

Nenhum valor anuncia uma libertação comprovada. A CLI conserva a máquina em `cleanup_pending`.

### Retoma e fecho

O mesmo `RUN` usa sempre a mesma geração e os mesmos IDs. Cada fornecedor só admite uma execução aberta, e um pedido novo com outra em dúvida devolve `another_run_active`. Um bloqueio comum com o RC32 mantém um só controlador a usar o Chrome.

- **Resposta perdida.** O controlador consulta o diário e a página. Nunca repete uma mensagem ou um clique com resultado desconhecido.
- **Tarefa em dúvida.** A autorização de computação fica só para a identidade exata até haver resposta, e `close` devolve `task_unconfirmed` sem arquivar. Uma tarefa recusada antes do envio recebe outro ID.
- **Criação em dúvida.** `close` devolve `uncertain/create_unconfirmed`. Na OpenAI, antes de pedir o fecho, `run --adopt UUID` associa a tarefa encontrada, se a página tiver o desafio do pedido. Nos outros casos, depois de verificar no fornecedor, usa `close --operator-confirmed none`, ou o `externalId` quando for conhecido.
- **Arranque ou paragem com prova tardia.** O Go recusa `destroy` ao lado de uma criação incerta. O controlador pede o arquivo ao mesmo adaptador com o ID original, depois de a prova anterior aparecer. Se a CLI ficar por reconciliar, `warnings` inclui `manager_unsettled`.
- **Location.** A mudança é registada antes de acontecer. Se não for reposta, há `location_not_restored` e `close` insiste antes de arquivar.
- **Falha definitiva.** `run` fecha sozinho. Um `blocked` conserva o estado para corrigir e repetir, exceto em `wired`, em que o RC32 já fechou o canal.

O adaptador é copiado para a pasta da execução, para que o fecho use o código que criou a sessão. Uma mudança do binário fixado devolve `policy_changed` até a política anterior voltar.

### Limites do RC33

- O ensaio real usou este controlador no Codex. Na Anthropic o percurso real foi o do pool da CLI com o perfil `pilot`. O RC34 confirmou o arranque automático de `wired` na Anthropic com a rede e o emissor preparados.
- Só executa `git-roundtrip-v1`. Os adaptadores recusam outros comandos.
- A partir do [RC35](cloud-bootstrap.md), a verificação positiva das integrações no mesmo arranque renova a observação por cinco minutos. O controlador admite o trabalho no gestor da geração isolada e verifica o recibo e os registos antes de revogar o acesso. Os diários anteriores e o ensaio com emissor simulado conservam o percurso direto para evitar um segundo envio.
- No `pilot`, retomar a tarefa mais de cinco minutos depois da verificação gasta mais um turno.
- Um `bootstrap` ou `verify` incerto na Anthropic não pode ser retomado pelo Go, embora o adaptador o suporte. A execução só pode ser fechada.

## Sequência

| Passo | Quem | Efeito |
| --- | --- | --- |
| `preflight` | Adaptador do fornecedor | Nenhum. Lê a configuração, o destino, o perfil e o diário da geração. Na Anthropic confirma o relé do Chrome sem abrir separadores |
| `integrations-preflight` | Verificador de integrações | Nenhum. Só quando o perfil tem Agent Home, transporte, CPA ou Desktop obrigatório. Confirma que a política privada consegue provar o perfil numa máquina com este nome e geração. Verifica o SHA-256 das ferramentas fixadas sem as executar |
| `create`, `bootstrap`, `verify` | Adaptador do fornecedor | Como antes. Na Anthropic consomem três turnos |
| `integrations` | Verificador de integrações | Admite a nova geração pelo modelo, prova cada requisito e aplica apenas o que `apply` autoriza |
| `mesh` | Coordenador | Só com `peers`. Continua a exigir `trusted` para a nova identidade |

Os passos prévios só correm em modo real. A simulação mantém a lista de passos anterior. `ProvisionPreview` no Go devolve o plano com os passos prévios e as recusas por turno, sem escrever estado nem chamar adaptadores.

## Bloqueios antes de criar

Uma resposta diferente de `ok` num passo prévio liberta a reserva local e a geração. A operação fica `blocked`, ou `failed` para uma recusa definitiva como `generation_exists`, com o motivo do adaptador e a entrada `provider:MOTIVO` ou `integrations:MOTIVO` em `obstacles`. `operation resume ID` repete a mesma verificação com o mesmo ID de pedido. `operation cancel ID` continua disponível enquanto só tiverem corrido passos prévios.

| Origem | Motivos típicos |
| --- | --- |
| Política Go | `integration_turn_scoped` (OpenAI com integrações), `server_turn_scoped`, `profile_not_approved`, `revision_not_pinned`, `adapter_not_approved`, `integration_proof_required` |
| Anthropic | `target_unknown`, `chrome_unavailable`, `unsupported_*`, `generation_exists`, `create_unconfirmed` |
| OpenAI | `target_unknown`, `missing_port`, `server_turn_scoped`, `agent_home_sync_unsupported`, `desktop_unsupported`, `generation_exists` |
| Integrações | `machine_unapproved`, `provider_mismatch`, `generation_mismatch`, `stale_generation`, `cpa_pool_unapproved`, `cpa_no_clients`, `transport_unapproved`, `transport_tool_unapproved`, `desktop_unapproved`, `desktop_pairing_unavailable`, `tool_unavailable`, `tool_digest_mismatch`, `integration_turn_scoped` |

Uma resposta incerta ou com identidades num passo prévio conta como `preflight_inconclusive`. Um passo prévio interrompido repete-se, porque é só de leitura.

## Turno da OpenAI

Uma tarefa Codex termina com o turno. Depois do `verify` não resta destino para o verificador de integrações. Por isso o coordenador recusa `create openai` com integrações antes de qualquer chamada (`integration_turn_scoped`). Com `auto`, essa recusa exclui a OpenAI e escolhe a Anthropic, se for elegível. Um perfil de tarefa sem integrações passa o `preflight` do adaptador e termina em `task_verified`, como antes.

## Lado do operador: modelo de provisionamento

Uma VM nova tem IDs que ninguém conhece antes de a criar. Sem modelo, o verificador devolve `machine_unapproved` e o perfil nunca chega a `ready` sem edição manual. O operador pode autorizar a admissão automática de novas gerações para um nome em `provision` na configuração privada do verificador:

```json
"provision": {
  "vm-a": {
    "provider": "anthropic",
    "route": {"kind": "exec", "argv": ["/usr/local/bin/fleet-cloud-shell", "vm-a"], "sha256": "<64 hex>"},
    "transport": {"tailnet": "example-tailnet.ts.net", "dnsName": "vm-a.example-tailnet.ts.net"},
    "desktopPairing": "operator"
  }
}
```

- A admissão exige uma derivação independente do ID externo na sonda: a sessão Anthropic vista na VM ou o `h1-` de uma máquina própria com marcador. Sem ela devolve `admission_unproven`. A OpenAI nunca é admitida.
- Na primeira prova de identidade fica fixado em `admitted.json` o ID externo, o ambiente T3, a impressão `m1-` observada e, quando o transporte passa, o endereço Tailscale. As provas seguintes da mesma geração têm de coincidir. Uma geração nova substitui a anterior e as antigas ficam recusadas com `stale_generation`.
- Sem `address` no modelo, aceita um único endereço do tailnet visto no destino, e só se o Tailscale do controlador vir o mesmo nó com esse endereço.
- Uma entrada fixa em `machines` para a mesma geração tem precedência sobre o modelo.
- `desktopPairing: operator` declara que o operador emparelha o Desktop depois da criação. Sem esta chave, um perfil com `desktop: required` é recusado antes de criar com `desktop_pairing_unavailable`. Com ela, `integrations` fica `blocked/desktop_link_missing` até ao emparelhamento e `operation resume` conclui sem nova criação.

## Agent Home e CPA numa VM vazia · RC30

Uma imagem sem Agent Home ficava em `agent_home_missing`, e `harness add` lê a primeira chave do pool. Na política privada do verificador, o operador pode autorizar as duas preparações:

```json
"distribution": {"url": "https://git.example.invalid/operator/agent-home.git", "revision": "<commit de 40 hex>"},
"pools": {"work": {"url": "http://100.64.0.1:8318",
                   "grant": {"argv": ["/usr/local/bin/fleet-cpa-grant", "work"], "sha256": "<64 hex>"}}},
"provision": {"vm-a": {"provider": "anthropic", "route": {"…": "…"}, "cpaAuth": "grant"}},
"apply": {"agentHomeInstall": true, "cpaGrant": true}
```

| Passo | Efeito no destino | Prova que conta |
| --- | --- | --- |
| `integrations-preflight` | Nenhum. Recusa `distribution_unapproved`, `distribution_revision_mismatch` quando o commit fixado não é a `revision` do perfil, `cpa_grant_unapproved` ou `cpa_grant_not_allowed`. Verifica o SHA-256 do emissor | — |
| Instalação | Só com `~/.agents` ausente. Clone de `main` sem configuração Git global nem credenciais, só pelo protocolo do URL, com `main` no commit fixado | A sonda seguinte vê um clone limpo em `main`, com esse `HEAD` e com o `origin` aprovado |
| Autorização | O emissor do operador devolve uma chave para a geração, válida no máximo 24 horas. O verificador regista o SHA-256 e entrega a chave por stdin num ficheiro `0600` da geração | O destino recebe 401 ou 403 sem chave e 200 com pelo menos um modelo com a chave. Só conta uma chave com a impressão registada para esta geração |

A repetição com o mesmo pedido volta a provar tudo sem reinstalar nem reemitir. Uma resposta perdida na instalação ou na entrega fica `uncertain` e `operation resume` verifica antes de agir. Uma chave alheia no destino dá `cpa_grant_unrecognized`. O verificador preserva-a e não a envia, mesmo com `apply.cpaGrant`.

## Auditoria de uma máquina própria antes da adoção

Para uma máquina `local` ou `ssh` que ainda não tem marcador, o operador pode testar Agent Home, Tailscale, CPA e Desktop antes de a adotar, sem efeitos, com a ação `audit` do [verificador](../adapters/integrations/README.md#auditoria-antes-da-adoção). O pedido é o de `integrations` com `"action": "audit"`. O Go não o envia.

- Exige a entrada completa em `machines`, com `machine` obtido por `--identify`. Nunca usa `provision`.
- Recusa divergências na política e na sonda de identidade antes de sondar os outros requisitos. Aceita a falta de marcador e assinala-a em `checks.marker`.
- Não configura, não cria o marcador e não escreve no estado. Responde sempre `blocked/audit_only` com `verified: false` e `checks` por requisito, cada um só com `status` e `reason`.
- A adoção e a prova continuam iguais: criar o marcador pelo adaptador de máquinas e correr `integrations`, que só devolve `ok` com marcador.

## Falhas e repetição

- Repetir o mesmo `create` com o mesmo ID só consulta o estado. O mesmo ID com outro perfil dá `request_conflict`.
- Uma resposta perdida do verificador deixa `integrations` pendente com `uncertain/invalid_receipt`. `operation resume` repete o passo com o mesmo `requestId`. O verificador volta a sondar antes de qualquer configuração, e compara os requisitos com o destino antes de o alterar. As restantes ações incertas mantêm a reconciliação manual.
- Uma criação incerta segue a regra existente: só `lookup` no diário do adaptador.

## Prova offline

```sh
umask 077
unset CPA_POOL_KEY
go test -count=1 -run 'TestProvision' ./internal/control
(cd adapters/integrations && python3 -B -m unittest discover -s tests)   # inclui test_rc30.py
(cd adapters/anthropic && python3 -B -m unittest discover -s tests)
(cd adapters/openai && python3 -B -m unittest discover -s tests)
python3 -B scripts/smoke_provision.py
python3 -B -m unittest discover -s tests/cloud/rc33/provision
```

O script compila a CLI do checkout para uma pasta temporária, ou usa o caminho indicado como argumento. Usa os adaptadores Anthropic e OpenAI reais com páginas simuladas, o verificador real com a sonda `sh` sobre uma VM sintética num HOME privado, e serviços CPA e Desktop falsos em loopback. Cobre a recusa antes de criar, a correção da política e retoma, a admissão da identidade, o emparelhamento do Desktop, a perda de uma resposta do verificador, a repetição, o conflito de ID, o cancelamento e o turno da OpenAI. Conta sempre uma única sessão Anthropic.

## Limites

- **Perfil completo.** No ensaio offline o relé, a rota `exec`, o Tailscale, o CPA e o Desktop são simulados. A rota `exec` para uma VM Anthropic continua a depender de um executável do operador.
- **Credenciais.** Nada cria contas, chaves Tailscale ou tokens do Desktop. As autorizações CPA vêm de um emissor do operador, que garante o pool, a validade e a revogação. A VM tem de chegar ao tailnet. O verificador só prova e, com `apply`, atualiza ou instala o Agent Home, cria perfis CPA pelo Agent Home ou entrega uma autorização limitada.
- **RC30.** A instalação só clona. Não corre `agent-home bootstrap`, por isso a VM fica sem plugins, MCP e perfis T3 do Agent Home. A prova CPA mostra que o pool aceita a autorização a partir da VM, não que os agentes da VM a usem. A integridade da distribuição depende do commit fixado e do `fsck` do Git, sem assinatura. A distribuição Git foi local à máquina de destino. O ensaio entre máquinas usou o `curl` real.
- **Desktop.** O emparelhamento continua manual. O verificador não o consegue automatizar sem códigos de uso único.
- **Malha e trabalho.** Um perfil com `peers` continua a parar em `identity_approval_required` até haver `trusted` para a nova geração. `fleet run --provision` continua a devolver `workload_approval_required` até haver `workloads.targets` para a nova identidade.
- **Turnos.** Na Anthropic, `create`, `bootstrap` e `verify` consomem três turnos. O passo prévio não consome nenhum.
- **Auditoria.** É manual e só para máquinas próprias. Não substitui a prova de `integrations` nem conta para `ready`. Sem recibo, não tem idempotência por ID.
- **Confiança TOFU.** A impressão `m1-` e o endereço do tailnet de uma geração nova são aceites na primeira prova, ligados à sessão derivada na VM. Não há atestação do fornecedor.
