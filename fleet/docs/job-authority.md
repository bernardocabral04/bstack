# Árbitro de submissões de computação

A política do gestor pode exigir um árbitro para todos os pedidos de computação com `receipt-v1`. Não se aplica às conversas T3. O [gestor](../internal/control/job_authority.go) grava a admissão e a identidade do árbitro antes de o consultar. Sem esta opção mantém o protocolo anterior.

Para um único gestor, inicializar uma vez no mesmo `HOME` privado da CLI. Para coordenadores em máquinas diferentes usar um adaptador fixado que transporte o mesmo protocolo até **uma só base** num anfitrião de confiança. Cada processo precisa de ver as mesmas decisões. Duas bases independentes não garantem exclusividade. A prova RC39 usa SSH.

```sh
umask 077
/caminho/absoluto/fleet-authority init
fleet adapter --json digest /caminho/absoluto/fleet-authority
```

Em `workloads` conservar o adaptador de computação e os destinos autorizados. Acrescentar `authority` com os dois campos `path` e `sha256` do executável de arbitragem. A CLI usa o caminho absoluto e o resumo tanto na admissão como na recuperação. Uma mudança exige preservar a instalação anterior para reconciliar os trabalhos em curso. O operador privado de `fleet provision` aceita o mesmo objeto na raiz para o perfil `wired`.

A base é `~/.local/state/fleet/authority/tickets.sqlite`. A execução normal nunca a cria. Guardar a base em disco local privado, sem a substituir por uma cópia antiga. Perder ou reverter a base pode destruir a garantia de unicidade. Se faltar, parar os envios e reconciliar os registos de todas as gerações. Não voltar a executar `init` sobre um histórico perdido.

## Decisões

Um pedido JSON por stdin. A resposta JSON tem `request` igual ao pedido completo e `decision` com a decisão. Versão 1, `key` igual ao SHA-256 do identificador serializado, `binding` vinculado à identidade completa, intenção e resumos dos adaptadores, `nonce` novo de 24 dígitos hexadecimais por chamada. O árbitro não recebe o comando, a saída ou os identificadores em claro. Um pedido com a mesma chave e outra vinculação recebe `conflict`.

| Ação | Efeito |
| --- | --- |
| `reserve` | Insere a vinculação uma vez e guarda o `ticket` aleatório do processo. O sucesso devolve `reserved` |
| `consume` | Só o titular do mesmo `ticket` pode passar de `reserved` a `spent`. O árbitro confirma a transação antes de devolver `dispatch` |
| `inspect` | Consulta o estado. Nunca concede autorização para enviar |
| `reconcile` | Se a reserva ainda não foi consumida, cancela-a de forma definitiva. Caso contrário permite apenas consultar o resultado |
| `complete` | Confirma o resumo `outcome` do estado terminal e código de saída. Uma repetição só confirma o mesmo resultado |

Usar `fleet job status ID` para observar. Depois de confirmar que o controlador caiu, usar `fleet job reconcile ID` se for necessário cancelar uma reserva não consumida. A decisão de cancelamento disputa a mesma transação que o consumo. Se vencer, o resultado local é `blocked/not_dispatched`. Um pedido consumido sem prova verificável permanece `uncertain`, mesmo que o executor ainda não reconheça o recibo. Não atribuir outro identificador ao mesmo trabalho para tentar de novo.

Esta garantia cobre a admissão única por identificador, enquanto os participantes respeitam a política e o armazenamento é preservado. Não garante execução, nem impede uma chamada direta ao fornecedor por quem detenha as credenciais.

## Recuperação numa reserva sem permissão de envio

O RC40 permite que a [réplica promovida](operations.md) confirme o resultado mesmo sem a pasta do coordenador original. A origem mantém a política normal. A reserva recebe a admissão pela réplica síncrona antes da entrega. Precisa de uma via independente até ao mesmo árbitro e de um leitor de recibos no executor. O leitor deve conferir a identidade no destino e devolver o resultado persistido. Repetir os identificadores recebidos no pedido é insuficiente.

Na prova Anthropic do RC41, a VM guarda o resultado de Git. Antes de autorizar o envio, o supervisor associa o leitor a um único recibo da geração. Só a consulta exata devolve a prova. A credencial de leitura não permite associar outro recibo nem fechar o serviço. A reserva valida o resultado e o árbitro confirma o resumo. O canal de laboratório depende do Mac e o serviço tem um prazo de 15 minutos. A criação normal de uma máquina não instala esse serviço.

No RC42, a VM inicia a ligação à reserva. Só após a promoção e a consulta de `spent` é que a reserva pede o recibo. A VM devolve o resumo autenticado do documento persistido. O supervisor da reserva autoriza o fecho com uma chave distinta, depois de conferir a decisão final do árbitro. Se a confirmação do fecho não chegar, manter o resultado da tarefa e verificar o estado dos acessos separadamente.

O RC43 separa a confirmação de conclusão no árbitro da confirmação de paragem na reserva. A reserva grava `closing` antes de autorizar a paragem e `closed` antes de reconhecer a confirmação à VM. A VM pode repetir a confirmação com um novo desafio. A CLI exige que a prova de fecho identifique o recibo e o resumo exatos e que a única decisão final do árbitro corresponda à mesma admissão.

No RC44, a decisão `complete` e o resultado Git continuam verificáveis se o processo da reserva morrer a aguardar o fecho. A chave de confirmação é independente das chaves de leitura e paragem. O [leitor de retoma](../scripts/receipt/node.py) verifica a execução, o identificador do pedido, a geração, o recibo, o resumo do resultado, os desafios já usados e o prazo. Só aceita `closed` e só responde `done` ao recibo original. Não recebe as credenciais do árbitro nem abre outra sessão de trabalho.

Com o segundo caminho do RC45, a Linux Box 1 só aceita confirmações após verificar a sequência de decisões, a única linha concluída, o bilhete e o pedido da geração. A VM recebe a chave de confirmação secundária cifrada durante a preparação. A Linux Box 2 não precisa dessa chave. O [controlador](../scripts/receipt/provision.py) cruza a confirmação com o recibo da origem e com os registos das duas Linux Boxes antes do arquivo. O mecanismo continua a precisar dos registos da Linux Box 2 para a reconciliação.

O RC46 permite que o árbitro conserve também o resultado. A origem fixa os resumos do pedido, da autorização e da identidade associada ao recibo antes de devolver `dispatch`. O árbitro valida a sequência e a linha única, grava a auditoria de forma atómica, sincroniza o ficheiro e a pasta e relê a prova antes de responder à reserva. A confirmação que recebe da VM fica associada ao resumo dessa auditoria. A CLI compara os registos com os da origem, recalcula o resultado esperado e recusa o arquivo perante qualquer divergência. O árbitro não recebe a linha de comandos, credenciais da conta ou identificadores da VM em claro.

No RC47, o árbitro guarda a chave exclusiva de confirmação, o nome da execução, o resumo da auditoria e o prazo monotónico num ficheiro privado. Transmite ao supervisor apenas o resumo desse ficheiro para validar a retoma. Depois de uma interrupção, um novo processo verifica os dois resumos e a decisão terminal e consome o ficheiro antes de receber mensagens. Herda o socket do túnel e não volta a abrir o serviço de admissão. A perda do supervisor, da máquina ou do próprio túnel da Linux Box 1 fica fora desta recuperação.

No RC48, a reserva consegue confirmar uma decisão cuja resposta se perdeu. A porta de consulta mantém-se aberta na Linux Box 1 durante a troca de processo. O leitor só aceita o endereço da Linux Box 2 e autentica o desafio por HMAC com uma chave exclusiva da geração. O pedido e a resposta usam etiquetas distintas, o identificador da execução, um desafio aleatório e o resumo da auditoria completa. O leitor relê o ficheiro privado, confere o resumo e marca o uso antes de responder. A reserva compara a resposta com a sequência de decisões, o bilhete e o resultado que esperava. Uma resposta em falta ou divergente bloqueia a paragem. A janela de confirmação mantém o prazo original.

Na política privada da reserva, conservar `workloads.targets` com os valores exatos de nome, geração, ambiente, máquina e arranque e o modo `compute`. Omitir `workloads.compute` e `workloads.authority`. Configurar este objeto em `workloads.receiptRecovery`, com os resumos reais de `fleet adapter --json digest CAMINHO`.

| Campo | Origem do valor |
| --- | --- |
| `sourceAuthority` | Objeto original com `path` e `sha256`, incluindo o caminho absoluto na origem. Serve apenas para comparar com a admissão |
| `sourceAdapter` | Valor original de `workloads.compute.sha256` |
| `authority` | Objeto com `path` e `sha256` do cliente local para a mesma base do árbitro. Precisa apenas de `inspect` e `complete` |
| `reader` | Objeto com `path` e `sha256` do leitor local que aceita o protocolo de estado de `receipt-v1` |

O Fleet rejeita uma consulta ativa na réplica passiva antes de contactar o árbitro. Após promoção, tanto o gestor como `fleet job reconcile ID` consultam a decisão. Uma reserva ainda por consumir fica pendente. Um cancelamento já confirmado devolve `not_dispatched`. Só `spent` ou `complete` permitem chamar o leitor, sempre com `status`, sem argumentos. A resposta precisa de coincidir com a identidade completa e o recibo. Para concluir, o árbitro tem de confirmar o mesmo estado e código de saída. Uma resposta perdida permite repetir a leitura. A política não permite cancelar, enviar ou ler logs por esta via.

Para [fleet-compute](compute.md#recibos-após-promoção), usar um operador com `argv` definido como `receipt-only`. Limitar também o transporte e a conta de sistema. Os resumos fixam o código do cliente local. A escolha de uma base única, as chaves do destino e o controlo de acesso no servidor continuam a cargo do operador. Um novo par criado por `replica rebuild` exige rever a política. O leitor só atua no papel de reserva promovida. Os adaptadores que guardam a única prova na origem precisam de uma via de consulta própria.
