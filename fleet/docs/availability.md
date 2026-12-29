# Medir 24 horas de trabalho nos fornecedores

[O que falta](readiness.md) · Dois destinos em dois computadores, RC61 · Diagnóstico e ensaios da RC60 · Ensaios da RC57 · Ensaios da RC56 · 24 horas do gestor na RC30

**RC66 · Diagnóstico curto**. O modelo do Codex recusou iniciar o executor. Os dois destinos ficaram sem registo. O teste Git local e a entrega HTTPS da Anthropic não contam como intervalos de disponibilidade.

O observador pergunta uma vez por minuto se cada fornecedor executa trabalho. **Ainda não houve uma medição de 24 horas na Anthropic ou na OpenAI.** Na RC63, os dois destinos passaram a verificação pública a partir da Linux Box 2. O turno da OpenAI terminou sem executar o programa e a quota da Anthropic impediu o envio. A janela de uma hora não começou. Sem registo da VM, não há intervalos a classificar. Os dois destinos foram retirados. Ver [requisitos](#requisitos-para-iniciar).

## O que conta como disponível

O dia tem 1 440 intervalos de um minuto. Em cada um, o observador envia um desafio novo. A VM executa uma tarefa Git, relê o objeto e devolve um recibo assinado com a chave da geração. O observador confirma a assinatura, a identidade, o desafio e o resultado.

| Resultado do intervalo | Significado |
| --- | --- |
| `worked` | Chegou a tempo um recibo válido de pelo menos `workers` máquinas |
| `unavailable` | O observador perguntou e não obteve prova de trabalho. A causa fica registada |
| `unobserved` | O observador não conseguiu perguntar. Não é atribuído ao fornecedor nem conta como disponível |
| `pending` | O intervalo ainda não passou, ou o ensaio terminou antes |

Um HTTP 200 sem recibo dá `unavailable` com `http_without_work`. O relatório mostra lado a lado as respostas HTTP e o trabalho feito. Um recibo que chega depois do intervalo conta em `work.late` e não altera o resultado. Prova que a VM trabalhou sem ser vista, por exemplo durante uma falha de rede.

O denominador é sempre 1 440. `proven` divide `worked` por esse total. `atMost` admite que todos os intervalos por observar teriam corrido bem. O valor real das observações está entre os dois. `whileObserved` exclui os intervalos por observar e não serve para declarar o objetivo cumprido.

| Modo | Para que serve | `simulated` | `countsAs24h` |
| --- | --- | --- | --- |
| `day` | 1 440 intervalos de um minuto | `false` | Só com todos os intervalos preenchidos e 86 400 s de relógio real |
| `window` | Medição real mais curta. Exige `slots`, até 1 440, e mantém um minuto de cadência | `false` | Nunca |
| `rehearsal` | Ensaio com `slots` e `period` à escolha | `true` | Nunca |

`window` permite medir as horas que a autorização cobrir sem esperar por um dia completo. Um canal de laboratório é recusado em `day` e `window` com `laboratory_channel`, e o relatório mostra `duration.laboratory`. Esse campo é declarado pelo canal. Fica `null` se o `probe` não o disser.

## O que mede

| Medida | Origem |
| --- | --- |
| Tempo observado | `coverage.longestRun` é a maior sequência com trabalho. `coverage.generations` mostra desde e até quando cada lançamento trabalhou |
| Capacidade | Número de máquinas com recibo por intervalo, CPU, memória, disco, carga e duração da tarefa, lidos na VM |
| Objetivo | Disponibilidade, recuperação, intervalos por observar, integridade e orçamento. Cada um dá `met`, `missed` ou `unknown` |
| Ciclo de vida | Gerações admitidas, mudança de arranque, reinício do executor e estados declarados pelo canal |
| Suspensão | Declarada pelo canal, ou deduzida quando o tempo de atividade da VM avança menos do que o do observador. O valor deduzido é um mínimo |
| Expiração | `expiresAt` da identidade. Trabalho depois da validade é uma violação |
| Rede | `network_unreachable` por fornecedor. `commonNetworkLossSlots` conta os intervalos em que todos falharam, um sinal de que a falha pode estar deste lado |
| Recuperação | Por interrupção, um mínimo e um máximo em segundos, e se voltou no mesmo arranque, noutro ou noutra geração |
| Custo | Turnos, tokens e cêntimos declarados pelo canal, contados uma vez por `id`. Um valor desconhecido fica `null`. O valor final entra no [fecho](#fechar-e-concluir) |
| Observador | Reinícios, suspensão do computador e acertos do relógio |

Com um minuto de cadência, uma interrupção de um só intervalo pode ter durado quase dois minutos. O `preflight` avisa se o objetivo de recuperação for mais exigente do que a medição permite. O período até ao primeiro recibo aparece como arranque e conta como indisponível.

## Canal iniciado pela VM

A VM pede trabalho por HTTPS e devolve os recibos. O modelo só é usado para lançar o executor. **Uma geração custa os turnos do lançamento, em princípio um, e nenhum por intervalo.** O custo do dia depende do número de gerações.

| Peça | Onde corre | Função |
| --- | --- | --- |
| [relay.py](../scripts/availability/relay.py) | Um ou dois destinos, em `127.0.0.1` | Guarda desafios e recibos. Tem a chave do canal e não consegue assinar recibos |
| Entrada HTTPS | À frente de cada destino | Encaminha `/availability` com o nome estável. Aberta e fechada pelo dono do nome |
| [destinations.py](../scripts/availability/destinations.py) | Observador, ou quem tenha acesso a cada computador | Prepara os destinos, verifica o caminho e desfaz tudo |
| [relay_operator.py](../scripts/availability/relay_operator.py) | Observador | Reserva o orçamento, escreve o comando de lançamento, abre e fecha gerações |
| [relay_probe.py](../scripts/availability/relay_probe.py) | Observador | Contrato do `probe` sobre os dois destinos |
| [guest.py](../scripts/availability/guest.py) | VM | Executa a tarefa Git e assina |

Dependências que deixaram de existir:

| Antes | Agora |
| --- | --- |
| Um pedido por minuto a entrar na VM | A VM faz pedidos de saída que esperam até 20 s |
| Uma chave entregue por um canal cifrado | A VM cria a chave e devolve-a cifrada para o operador. O comando só leva um segredo de uso único |
| Ler a resposta da sessão | O registo chega ao destino. Enviar o comando continua a ser necessário |
| Executor instalado na imagem, T3 e relógio certo na VM | O comando descarrega o executor e confere o SHA-256. A tarefa não usa o T3 e os prazos são relativos |
| Os dois fornecedores prontos ao mesmo tempo | Cada fornecedor pode ter a sua configuração e o seu ensaio |
| Um único destino | O mesmo desafio segue pelos dois. A VM executa-o uma vez |

O [canal das imagens](image-channel.md) continua a ser outro serviço, com autorização de 15 minutos e um recibo por geração. Os dois podem partilhar os nomes HTTPS e a lista de rede, porque usam caminhos diferentes: `/poll` e `/availability`. Este canal dura até 48 horas e só transporta a tarefa Git fixa. Não aceita comandos.

**Falha do nosso lado.** Sem recibo, o `probe` verifica se o nome público chega ao destino que consultou. Se nenhum responder, o intervalo fica `unobserved` com `channel_down`. Se um responder, a falta conta contra o fornecedor.

### Preparar os destinos

`DESTINOS` abrevia `python3 -IB scripts/availability/destinations.py PASTA`, com uma pasta privada nova no observador. Um computador usa `NOME=COMPUTADOR:PORTA`. O computador é `local` ou um nome de SSH, e a porta só escuta em `127.0.0.1`.

Um Worker temporário usa `NOME=external:/pasta`. [O operador externo](../scripts/availability/external/external.py) prepara a pasta privada com `stage`. Só a subpasta `deploy` passa para quem publica. O dono da conta publica o Worker inativo e confirma o serviço. `up` ativa-o pelo tempo fixado em `stage`. O período tem de cobrir o arranque, a duração máxima da geração e dez minutos de margem. `stop` não prolonga esse prazo. `down` sela o destino. Para confirmar `gone: true`, o dono tem de retirar a classe e o serviço, e o operador repetir a verificação de fecho. Este destino não usa uma chave SSH de `gate`.

```sh
umask 077
unset CPA_POOL_KEY
DESTINOS new https://principal.exemplo.pt=local:18091 https://reserva.exemplo.net=reserva:18091
DESTINOS plan
DESTINOS up
DESTINOS channel anthropic --max-turns 1
DESTINOS channel openai --max-turns 1
DESTINOS verify anthropic
```

| Comando | Efeito |
| --- | --- |
| `plan` | Só leitura. Mostra bloqueios, avisos, o que os destinos partilham e o que já está publicado no Tailscale com esse nome |
| `up` | Copia `guest.py` e `relay.py` para uma pasta privada e arranca o relé num serviço temporário. Repetir não altera nada. O serviço não sobrevive a um reinício do computador. Correr `up` de novo recupera o mesmo estado |
| `channel` | Escreve `PASTA/FORNECEDOR/channel.json`, cria a chave do operador e devolve os argumentos do `probe`. `--max-turns` é o limite aprovado e deve coincidir com `budget.maxTurns` |
| `verify` | Faz o `CANAL check` descrito abaixo e confirma o certificado, a ausência de outro conteúdo na raiz do nome e se o caminho testado é público. Não gasta turnos |
| `stop` | Para os relés e conserva o estado. `up` retoma-os e `CANAL closing` continua a funcionar |
| `down` | Apaga serviços, pastas e ligações desta preparação. Recusa com uma geração por fechar, salvo `--abandon`, ou com um ficheiro desconhecido |

A ferramenta não abre a entrada pública nem altera Tailscale, DNS ou regras de rede. Se o nome for do Tailscale, `plan` mostra o comando para abrir e fechar. **Não mostra nenhum se a porta 443 já servir outro conteúdo**, porque um publicaria esse conteúdo e o outro apagava-o. Outra entrada HTTPS tem de permitir respostas com 35 s de espera, limitar ligações lentas e não registar o corpo dos pedidos. São recusados túneis temporários `trycloudflare.com`, IPs, portas e caminhos.

**Prova do caminho público.** Dentro da rede Tailscale, o mesmo nome pode resolver para a entrada privada quando a pública está desligada. Para usar um destino `ts.net`, fixa o serviço de DNS por HTTPS no momento de criar o canal. O serviço de DNS fica a conhecer os nomes. Usa um endereço aprovado, sem credenciais, parâmetros ou fragmento.

```sh
DESTINOS channel openai --max-turns 1 --resolver "$DNS_HTTPS"
DESTINOS verify openai
```

O `verify` e a [sonda](../scripts/availability/relay_probe.py) usam o endereço guardado em `channel.json`. A sonda confirma HTTP 200, IP público e a identidade do relé. Se faltar o recibo e nenhum caminho público estiver confirmado, o intervalo fica por observar. A resposta privada não serve de alternativa. Um recibo válido continua a provar trabalho mesmo que a consulta DNS falhe. A verificação requer `curl` com suporte para DNS por HTTPS.

Usar `--resolver` só em `verify` faz uma verificação pontual. Não configura a sonda. O canal recusa um endereço diferente do fixado. O diagnóstico da janela recusa destinos `ts.net` sem essa configuração.

Na RC62, `diagnose` também verifica se a instância pública é a que responde ao operador. Se faltar o serviço DNS exigido, indica `public_resolver_required`. Se a resposta pública faltar ou identificar outro relé, indica `public_route_unproven`. Esta leitura não reserva turnos. Para testar o registo, a espera e a paragem sem abrir uma sessão de fornecedor, usar um canal separado com `--max-turns 0`.

**O que os destinos partilham.** O observador usa a operação de leitura `place` em cada relé, mesmo com uma chave restrita. `shared` indica `same_computer` ou `same_internet`. Basta um IPv4 público em comum para assinalar a mesma ligação. `same_…_unknown` quer dizer que não foi possível comparar. O envio exige `shared: []`. Esse resultado não demonstra independência elétrica nem identifica os operadores de rede.

**Computador onde o observador não tem consola.** Levar `PASTA/destinations.json` para uma pasta privada nesse computador e correr aí `plan`, `up`, `stop` e `down` com `--here NOME`. `DESTINOS gate NOME` devolve a linha para `authorized_keys`. A chave só consegue pedir as operações desse relé. Acrescentar a linha é uma alteração de acesso, a aprovar pelo dono, e a retirar depois do `down`. Associar a chave ao nome do computador em `~/.ssh/config`.

O `channel.json` usa uma só ligação SSH por computador, que fecha após três minutos sem uso. Não pode mudar durante o ensaio, porque o `probe` confere o seu SHA-256. Retirar a chave não termina uma ligação aberta. Para cortar também o acesso por essa ligação, fechar as gerações, retirar o relé com `down` e confirmar que já não responde.

### Percurso de uma geração

`CANAL` abrevia `python3 -IB scripts/availability/relay_operator.py PASTA/FORNECEDOR`.

1. `DESTINOS channel` já criou a pasta. `CANAL check`, incluído em `DESTINOS verify`, percorre o nome público de cada destino como faria uma VM: registo, um pedido em espera de 20 s e paragem assinada. **Não gasta turnos.** Só avançar com `ready: true` no `verify`. A rede do fornecedor continua por provar.
2. No lançador OpenAI, `dispatch.py send` já reserva, envia e acompanha o arranque. Não executar `prepare` à parte. A reserva da RC63 está gasta. Nos percursos manuais, `CANAL prepare NOME N` gasta o orçamento e escreve `launch.sh`. `--hours` fixa o limite da VM, 27 por omissão.
3. No percurso manual, enviar o conteúdo de `launch.sh` uma única vez, pelo adaptador do fornecedor. Com `fresh: false` ou uma resposta incerta, procurar a sessão original. Não reenviar.
4. Confirmar o arranque. Para retomar a leitura do lançador OpenAI, usar `python3 -IB tests/cloud/rc61/dispatch.py startup PASTA/FORNECEDOR --wait 600`. No percurso manual, usar `python3 -IB scripts/availability/availability.py startup PASTA/FORNECEDOR NOME N --wait 600 --minimum 3900`. Os 3 900 segundos cobrem uma hora e cinco minutos de margem. Para um dia, exigir pelo menos 86 400 segundos mais a margem. Não executar `enrolled` antes desta verificação. Abrir o canal com um único registo pode impedir o segundo. Só avançar com `operational`, depois de confirmar os registos, a validade e um recibo de trabalho assinado.
5. `CANAL status` mostra há quantos segundos cada destino ouviu a VM, os turnos gastos e os lançamentos que restam.
6. `CANAL usage NOME N` regista `tokens` e `costCents` lidos no fornecedor, em JSON por stdin. Sem este registo ficam `null`.
7. `CANAL close NOME N` manda parar com uma ordem assinada, em até 20 s. `revoke` apaga a chave de imediato e a VM deixa de insistir ao fim de uma hora. Se os destinos desaparecerem, o executor termina no limite de `--hours`. Repetir o comando não prolonga esse limite.
8. `CANAL settle NOME N` e `CANAL closing` registam e mostram o [fecho](#fechar-e-concluir).

É possível repetir a leitura do arranque sem gastar outro turno. Se devolver código 5, consultar o motivo antes de prosseguir. Uma leitura inconclusiva nunca autoriza novo envio.

**Migrar sem perder intervalos.** Fazer os passos 2 a 4 para a geração N+1 enquanto a N trabalha. Quando `startup` confirmar `operational` para a nova geração, correr `admit`. Só depois fechar a N. Se a N terminar primeiro, o tempo até ao `admit` conta como indisponível.

**Comando repetido.** Na mesma VM só corre um executor. Noutra VM, o registo é recusado com `ticket_used`. Se duas VMs se registarem em destinos diferentes, `startup` responde `registration_conflict`. Não usar nenhuma das identidades. Fechar a geração e reconciliar os efeitos antes de decidir se há orçamento para outra.

## Requisitos para iniciar

`python3 -B scripts/availability/availability.py diagnose --channel PASTA --channel PASTA` indica o que falta, quem resolve e como. Funciona sem canais nem configuração, não gasta turnos e sai com 3 se houver bloqueios. `confirmInAccount` lista o que só se confirma na conta. O resultado de 25 de dezembro mantém os mesmos bloqueios.

Em 24 de dezembro de 2026 não encontrámos nenhum destino aprovado. A configuração privada do Fleet no Mac está vazia e os únicos nomes usados nas provas são reservados para exemplos. A Anthropic não tinha sessão iniciada nem ambiente `ccpool_` aprovado e a OpenAI não tinha `envId` nem `workspace` registados, segundo os guias da [Anthropic](anthropic-cli.md) e da [OpenAI](openai-cli.md#o-que-bloqueia-o-ensaio-real). Não consultámos as contas.

| Quem | O que falta |
| --- | --- |
| Operador | Um nome HTTPS estável, de preferência dois em máquinas e ligações à internet independentes, com `/availability` encaminhado |
| Operador | O objetivo, `maxTurns` e o limite de despesa por fornecedor. Os valores do [exemplo](../scripts/availability/config.example.json) são propostas |
| Frentes 1 e 2 | Os nomes na lista de rede de cada ambiente |
| Frentes 1 e 2 | Autorização para enviar `launch.sh` e deixar um processo ativo depois do turno, confirmada nas regras do fornecedor |
| Frentes 1 e 2 | Python 3.9, Git, curl e OpenSSL 3 na VM |
| Observador | Linux com systemd, OpenSSL 3 e acesso não interativo aos destinos. Numa máquina que não aloje o único destino |

Se o processo terminar antes de provar trabalho, a janela não começa. Uma perda durante a janela conta para a medição. Não compensar com um turno por minuto. Seriam 1 440 por dia e fornecedor.

### Identidade

Um ficheiro `0600` por máquina, igual na VM e no observador. A chave tem 64 algarismos hexadecimais aleatórios e é exclusiva da geração. No canal de dois destinos, `startup` recolhe a identidade depois de confirmar os dois registos. A identidade por si só não prova que o executor trabalha. Com outro canal, entregar a chave cifrada pelo provisionamento. O `probe` não a recebe.

```json
{"name": "anthropic-1", "generation": 1, "externalId": "ant-…", "environmentId": "…",
 "key": "<64 hex>", "expiresAt": 1798200000}
```

`expiresAt` vem em segundos Unix, ou `null` se for desconhecido. Na Anthropic, o executor compara `externalId` com a sessão quando `CLAUDE_CODE_REMOTE_SESSION_ID` existe no ambiente. No Codex a VM não conhece o ID da tarefa. `externalId` identifica o lançamento, com o prefixo `launch-`, e a frente 2 regista a que tarefa corresponde.

### Contrato do `probe`

É um executável com um pedido JSON em stdin e uma resposta JSON em stdout. O observador confere o SHA-256 antes de cada chamada, termina-o no prazo e nunca o repete no mesmo intervalo.

| Ação | Pedido | Resposta |
| --- | --- | --- |
| `describe` | `version`, `action` | `version`, `provider` e `effects` com `createsSessions: false`, `schedules: false`, `turnsPerSlot` e, se houver lançamentos, `turnsCommitted`. `laboratory` é opcional. Sem contactar o fornecedor |
| `observe` | `trial`, `index`, `challenge`, `workers`, `lookup` e `deadline` em segundos | `transport` (`ok`, `unreachable`, `refused`, `unknown` ou `channel_down`), `http`, `receipts`, `lifecycle` e `usage` |

O [spool_probe.py](../scripts/availability/spool_probe.py) é um exemplo com pastas. Com outro `probe`:

- Para o desafio atual, entregar a `guest.py once PASTA` um JSON com `trial`, `index`, `challenge`, `workers` e `expiresAt` em milissegundos Unix. Um pedido fora do prazo é recusado, para uma VM que acorda não executar os atrasados.
- Para cada entrada de `lookup`, só consultar o resultado. Com `guest.py`, acrescentar `"lookup": true`. Nunca voltar a executar.
- `lifecycle` tem `name`, `generation`, `state` e `expiresAt` opcional. Os estados são `running`, `suspended`, `stopped`, `archived`, `expired` e `unknown`. Um estado explica uma falha e nunca substitui um recibo.
- `usage` é uma lista de `id`, `turns`, `tokens` e `costCents`, ou `null` se não houver informação. Uma lista vazia afirma que não houve consumo.

A mesma VM não executa duas vezes o mesmo desafio. Se o processo morrer a meio, responde `uncertain`. Dois recibos diferentes para o mesmo desafio dão `conflict` e falham a integridade.

## Iniciar

Só a tarefa principal deve iniciar, depois de confirmar com as frentes 1 e 2 que as sessões estão reservadas para esta prova. O observador precisa de Linux com systemd, permanência de sessão, relógio sincronizado e Python 3.11. Copiar a pasta e guardar a configuração fora do Git, com modo `0600`.

```sh
umask 077
unset CPA_POOL_KEY
destino=$(ssh linux-box-2 'umask 077; mktemp -d ~/.fleet-availability.XXXXXXXX')
tar -cf - scripts/availability | ssh linux-box-2 "umask 077; tar -xf - -C '$destino'"
```

No computador do observador, a partir dessa pasta:

```sh
umask 077
unset CPA_POOL_KEY
fleet_day() { python3 -B scripts/availability/availability.py "$@"; }
fleet_day preflight "$HOME/privado/dia.json"
fleet_day start "$HOME/privado/dia.json" --confirm DIGEST
```

`preflight` não escreve nada. Devolve `ready`, `blockers`, `warnings`, `trial` e o `digest` que o `start` exige. Não prova que há trabalho, por isso `workProven` é sempre `false`. Três minutos depois do arranque, consultar `status`. Se nenhum fornecedor tiver `worked`, parar e corrigir o canal antes de gastar o dia.

**Um só lançamento.** O `trial` deriva de `requestId`. Repetir `start` devolve o ensaio existente com `launchedNow: false`. Outro `requestId` é recusado enquanto a conta estiver reservada. A configuração, as identidades e o código entram no `digest`. O código em execução é uma cópia dentro do ensaio.

Se `start` devolver `launch_unconfirmed`, com código 5, consultar `status`. Se `next` for `resume`, usar esse comando. Não mudar o `requestId`.

## Acompanhar e recolher

| Comando | Efeito |
| --- | --- |
| `status TRIAL` | Só leitura. `next` indica `wait`, `inspect`, `resume` ou `collect` |
| `admit TRIAL FORNECEDOR FICHEIRO` | Junta uma geração mais recente. A anterior deixa de receber pedidos |
| `resume TRIAL` | Retoma o mesmo ensaio depois de reiniciar o computador. Os intervalos perdidos ficam `unobserved` |
| `stop TRIAL` | Termina mais cedo e conserva a prova. Os intervalos restantes ficam `pending` |
| `collect TRIAL --out PASTA` | Copia o diário, o relatório e o manifesto para uma pasta nova, sem chaves |
| `cleanup TRIAL --collected SHA256` | Apaga o ensaio terminado e liberta as contas. Exige o `journalSha256` da recolha final |
| `baseline FICHEIRO` | Lê o registo de 24 horas da RC30. Não o soma aos fornecedores |

O observador corre numa unidade temporária do systemd. Se o processo morrer, é relançado após cinco segundos, com o mesmo horário. Um intervalo já perguntado não volta a ser perguntado. A unidade não sobrevive a um reinício do computador.

`cleanup` recusa uma unidade ativa, um diário por recolher ou um ficheiro desconhecido. Só apaga a pasta do ensaio. As sessões cloud, os canais, os executores e as pastas nas VMs são retirados por quem os criou. Fica um registo curto para impedir a reutilização do `requestId`.

## Fechar e concluir

O fim das 24 horas não fecha as sessões. Pela ordem:

1. `collect` guarda a medição.
2. `CANAL close NOME N` em cada geração, incluindo as que não deram notícias.
3. Arquivar no fornecedor e guardar o registo de consumo e de libertação num ficheiro privado.
4. `CANAL settle NOME N` com esse resultado em JSON por stdin. `evidence` é o SHA-256 do ficheiro. Sem ele são recusados um custo ou uma libertação. Cada leitura nova junta-se às anteriores.
5. `conclude PASTA_RECOLHIDA --channel PASTA --channel PASTA` junta o dia, o custo e o fecho. Pode repetir-se quando o consumo aparecer mais tarde.
6. `cleanup`, `DESTINOS stop` e fechar a entrada pública. Os relés parados continuam a mostrar o fecho.
7. `DESTINOS down` só depois de guardar o último `conclude`. A partir daí `closing` deixa de poder provar a paragem. `gone: true` confirma que não ficou serviço, pasta, ligação ou entrada aberta. Conservar a pasta do operador até `closed: true`.

```json
{"archived": true, "released": false, "tokens": 1200, "costCents": null, "evidence": null}
```

| Campo de `closing` | Significado |
| --- | --- |
| `executor: stopped` | Todos os destinos responderam com a paragem a um pedido assinado pela VM |
| `stopping` | Falta pelo menos um destino. O executor continua a consultá-lo |
| `limit_passed` | Passou o prazo do registo e o limite local. Não houve confirmação |
| `never_enrolled` | O comando nunca se registou. A sessão pode existir e ter custo |
| `unproven` | Nenhuma das anteriores |
| `release: unproven` | O fornecedor não comprovou a libertação. Um arquivo não chega |

`complete: true` exige um dia real nos dois fornecedores, canais que não sejam de laboratório, custo conhecido e todas as gerações fechadas, arquivadas e libertadas. `missing` enumera o resto. Não diz se o objetivo foi atingido, que fica em `objective` de cada fornecedor. **Hoje a OpenAI não tem forma de comprovar a libertação, por isso `complete` ficará `false`.** O mesmo vale para as sessões alojadas da Anthropic. Nesse caso, publicar a medição com a libertação por provar.

`conclude` sai com 5 enquanto faltar alguma prova. `closing` faz o mesmo enquanto não estiver tudo fechado. Nenhum dos dois contacta o fornecedor.

## Evidência anterior

| Prova | O que mostra | Porque não basta |
| --- | --- | --- |
| RC30, 1 436 de 1 440 | O gestor recuperou de três cortes. `baseline` lê os mesmos números com este contador | Dois processos numa Linux Box. Nenhum fornecedor |
| [OpenAI, dezembro](../adapters/openai/README.md#o-que-se-sabe-sobre-recuperação) | O HTTP respondeu durante 6 h 12 min. Às 8 e às 24 horas o arranque tinha mudado e o processo não respondia | Respostas HTTP, sem trabalho por intervalo |

## Limites

- **Nada disto correu num fornecedor.** Falta saber se o executor sobrevive ao fim do turno, se o proxy de saída aceita pedidos longos e quanto dura uma geração.
- O comando de lançamento contém um segredo de uso único visível para o fornecedor e para quem ler a sessão. Quem o usar primeiro regista a sua VM. Expira ao fim de uma hora por omissão.
- `channel_down` depende do que o observador vê. Uma falha de rota só entre a VM e o destino conta contra o fornecedor. Depois de um corte do nosso lado, a VM pode demorar 15 s a voltar.
- Um relé pode reter mensagens ou mandar parar a VM. Não consegue inventar trabalho.
- **Entradas temporárias.** Os dois destinos HTTPS da RC62 passaram a verificação a partir da Linux Box 2 e foram retirados. O ensaio não mede o acesso a partir das VMs nem a continuidade durante uma falha da ligação do observador.
- Os recibos ficam no destino sem limpeza automática até `DESTINOS down`.
- A assinatura impede que o canal invente um recibo se não tiver acesso à chave. Não é uma atestação do fornecedor. Quem controlar a VM ou a conta do observador pode assinar.
- A tarefa Git prova que a VM executa processos e escreve em disco. Não prova que o modelo, o T3 ou o CPA respondam.
- Um observador num só computador não distingue sempre a sua rede da do fornecedor. Os casos comuns aos dois ficam assinalados.
- `executor: stopped` prova que a paragem foi entregue a um pedido da VM. Não observa o processo a sair.
- O custo é o que o canal ou o operador declara. O SHA-256 fixa o ficheiro de prova, mas ninguém confirma o conteúdo. Os clientes oficiais [não indicam o valor em dinheiro](openai-cli.md#identidade-e-prova), por isso `budget` pode ficar `unknown`.
