# Acesso integral entre ambientes

[Início](../README.md) · [Critérios do piloto](roadmap.md)

O objetivo é que **cada ambiente T3 admitido consiga executar trabalho com `full-access` em todos os restantes**, inclusive entre fornecedores. O operador aprova a entrada da identidade individualmente ou por uma política prévia. A criação de uma máquina e a sua entrada no grupo de confiança são decisões separadas.

## Revogar trabalho no T3 após um reinício

Para uma operação individual, usa `Work.revoke_t3(base, interrupt)` de [scoped_work.py](../adapters/mesh/scoped_work.py), como no destino do RC23. O método genérico `revoke(status, interrupt)` só fornece ao chamador o ID da execução inicial. A variante T3 bloqueia primeiro os efeitos e segue as continuações registadas na base do destino. Havendo uma retoma pendente, mais de uma continuação ou uma identidade por confirmar, o resultado fica incerto. É preciso voltar a consultar o destino antes de declarar o trabalho cancelado.

O ensaio com quatro processos cobre a revogação por direção. Para ambas as modalidades, atualizar também a cópia que lê o estado no destino. As instalações RC33.3 continuam sem esta correção.

## Primeiro ensaio · 18 de dezembro de 2026

**Acesso bidirecional confirmado em dois ambientes descartáveis.** Em duas instâncias T3 v0.1.16 isoladas no mesmo Linux, a criação de projetos passou nos dois sentidos com `full-access` e foi recusada com `auto`. A rotação e a revogação no destino passaram, incluindo o regresso de uma origem desligada. O teste usa uma rede de loopback privada e clientes MCP sintéticos. Nenhum dos pares abaixo participou.

## Segundo ensaio · 18 de dezembro de 2026

**Duas VMs da Anthropic passaram a mesma prova** sobre uma ligação privada com identidades distintas. A revogação por sentido sobreviveu ao reinício do T3 de origem. Este resultado cobre o caso de duas máquinas do mesmo fornecedor. A matriz seguinte exige um par entre fornecedores.

## Terceiro ensaio · 18 de dezembro de 2026

**OpenAI → Anthropic passou com o cliente pré-instalado.** O T3 confirmou duas escritas, incluindo uma após rotação, e recusou a criação com `auto` e após revogação. Na repetição inversa, Anthropic → OpenAI passou os mesmos controlos. A OpenAI recolheu pedidos de uma fila privada com operações limitadas. Os testes usaram pares distintos e ligações de rede iniciadas pela OpenAI. Na prova simultânea, o mesmo par passou seis escritas e duas recusas. Revogar cada sentido preservou a sessão do outro e permitiu nova escrita. O novo emparelhamento foi explícito. A delegação simultânea passou depois noutro par descartável. As duas origens receberam respostas verificadas de agentes ACP determinísticos.

## Quarto ensaio · 19 de dezembro de 2026

**Delegação com modelos reais pelo CPA Work.** A Anthropic recebeu o resultado de GPT-6 Luna em 5,404 s e a OpenAI o de Claude Haiku 5.5 em 5,070 s. Os pedidos sobrepuseram-se durante 886 ms. O Ryzen autenticou as inferências e permaneceu fora da malha T3 descartável. Os dois destinos usaram adaptadores ACP com operações fixas. Fica por demonstrar o cancelamento de trabalhos entre fornecedores e a renovação autónoma.

## Quinto ensaio · 21 de dezembro de 2026

**Quatro T3 v0.1.16 descartáveis no Mac.** As 12 direções aceitaram escritas pelo MCP. O Fleet sinalizou a janela de renovação e rodou as 12 sessões após o guião emitir uma nova concessão. A admissão e o modelo foram simulados. A prova local não altera os resultados por máquina na matriz abaixo.

Ao retirar um ambiente, o T3 recusou novos acessos nas direções testadas e as seis ligações entre os restantes ambientes continuaram operacionais. Os dois turnos afetados terminaram localmente sem receber cancelamento. Para validar o corte de emergência, confirmar no destino que cada turno abrangido parou, que nenhum produziu efeitos posteriores e que o turno de controlo entre os ambientes restantes pôde terminar.

## Sexto ensaio · 21 de dezembro de 2026

**Cancelamento seletivo no destino.** O Fleet interrompeu o primeiro turno de uma conversa e uma continuação noutra. Um terceiro turno de uma origem autorizada terminou no mesmo destino. Num par separado, o corte funcionou com a origem desligada e o acesso antigo foi recusado após reinício. O ensaio autorizou a paragem forçada nos T3 descartáveis e usou agentes ACP sintéticos. O RC23 confirmou a interrupção local durante a receção de texto dos dois modelos pelo CPA Work. Entre VMs houve um timeout TLS e, na preparação seguinte, o Codex recusou o cliente. Ver [como autorizar a paragem e retomar um corte pendente](../adapters/mesh/README.md#cancelamento-na-revogação).

## Sétimo ensaio · 22 de dezembro de 2026

**RC23 com autorização por operação.** A autenticação OAuth ficou em cada T3 local. O operador cruzou desafios entre sessões autenticadas e entregou as respostas do CPA Work. O destino interrompeu o turno abrangido antes da escrita em 1,675 s na Anthropic e 1,684 s no Codex Cloud. A autorização isolada também passou durante o streaming no Mac. A matriz mantém a classificação anterior porque a nova prova não usa vínculos de acesso integral.

## Oitavo ensaio · 22 de dezembro de 2026

**RC23 com transporte autónomo.** Cada origem enviou um pedido e, após o primeiro texto do modelo, revogou-o sem intervenção manual. A fila recebeu a confirmação ACP após 523 ms na Anthropic e 782 ms no Codex. Os dois controlos terminaram. A autorização foi limitada à operação. O cliente CPA ficou no Mac e a fila temporária foi removida.

**RC24 com recuperação automática.** Durante o streaming nos dois sentidos, o processo coordenador foi morto e a fila principal apagada. A reserva preservou os quatro eventos confirmados e terminou com 14. As confirmações ACP chegaram 784 ms após a revogação na Anthropic e 762 ms no Codex. O supervisor no Mac conservou as ligações ao CPA. A recuperação da fila aplica-se às operações com autorização limitada.

**RC25 com perda do cliente Work.** Os fluxos originais foram interrompidos. O supervisor reconciliou os recibos em 1,498 s desde o corte. A reserva promoveu-se e reconstruiu uma réplica com o histórico completo. As confirmações ACP chegaram 526 ms após a revogação na Anthropic e 752 ms no Codex. O cliente substituto concluiu dois controlos novos diretamente pelo CPA Work.

**RC26 com reserva no Ryzen.** O Ryzen assumiu a fila sem instruções do Mac após 5,028 s sem sinal. A cópia reconstruída foi promovida após as confirmações ACP de ambas as VMs. Os 14 eventos finais coincidiram com a leitura independente. O teste conserva os serviços de encaminhamento. Esta autorização limitada por operação não acrescenta ligações à matriz seguinte.

## Nono ensaio · 23 de dezembro de 2026

**RC33 entre as duas Linux Boxes, sem o Mac no percurso.** Um T3 v0.1.17 descartável em cada máquina escreveu e concluiu uma tarefa sintética no outro, nos dois sentidos. A firewall da Linux Box 2 descarta ligações novas para portas de laboratório, o que explica a falha direta do RC32. Por isso, a Box 2 inicia a ligação à Box 1 por TLS mútuo e as chamadas inversas usam as ligações já abertas. Passaram a rotação, um corte de 45 s sem novo emparelhamento e a revogação de um só sentido. O Mac lançou o ensaio e trocou os certificados públicos. O RC34 torna essa via [persistente e ligada ao gestor](#ligação-persistente-entre-máquinas).

## RC27 · renovação autónoma em quatro T3 isolados

O RC21 só renovou depois de o guião emitir uma concessão nova. O vínculo T3 dura 30 dias e a concessão costuma acabar antes, por isso a rotação não prolongava nada. A concessão pode agora fixar [`sessionSeconds`](../adapters/mesh/README.md#policyjson), a idade máxima de cada sessão T3 dentro dela. Com uma concessão longa e sessões curtas, o `fleet daemon start` roda as sessões antes do limite sem nova decisão do operador. Corta a direção que não conseguir rodar. Quando a concessão acaba, a rotação deixa de estender e o Fleet revoga.

O guião RC27 aceita `--bundle` com a instalação verificada ou compila o Fleet deste checkout. Reaproveita o laboratório do RC21 com quatro T3 descartáveis e identidades distintas no sandbox. O operador escreve uma concessão por direção uma só vez. A prova com a versão instalada usou uma ronda de renovação. O guião permite pedir mais rondas.

- 12 direções ligadas e escritas pelo MCP, com o `expiresAt` do Fleet limitado pela sessão.
- Por omissão, duas rondas em que o daemon roda as 12 sessões sozinho. As sessões antigas desaparecem do destino, o SHA-256 da política não muda e não há revogações nem sessões a mais.
- Com quatro turnos ativos, `fleet remove d` interrompe b→d e d→a no destino e preserva os controlos b→c e c→a, um deles no mesmo destino. O adaptador revoga exatamente as seis direções de d, as seis restantes mantêm a sessão e voltam a passar a escrita. As concessões antigas de d, ainda no prazo, não voltam a ligar.

Para correr no Mac, com o runtime T3 0.1.16 e admissão pela frota. Demora cerca de 30 minutos:

```sh
unset CPA_POOL_KEY; umask 077
~/.agents/bin/agent-home fleet run --suite -- python3 -IB scripts/rc27_mesh.py
```

O resultado válido termina em `PASS rc27`, `host cleanup stray processes 0 … open 0 lab removed True` e `exit 0`. A admissão das máquinas continua simulada e as quatro identidades partilham o mesmo Mac. A prova entre Mac, Ryzen, Anthropic e Codex continua por fazer.

## RC54 · prontidão e cortes independentes

O ensaio RC54 usa quatro T3 simulados. Na RC54.2, o gestor regista os cortes sem confirmação e continua a tratar as outras direções. A [verificação de prontidão](../internal/control/mesh.go) e os [testes do motor](../internal/control/cloud_mesh_test.go) incluem o caso de uma operação cloud cuja resposta se perdeu.

### Saber se a malha está pronta

```sh
fleet mesh ready --expect 4 --json   # 0 pronta, 3 com razões
fleet mesh verify --request-id ID    # repete a escrita de prova em todas as direções
```

`mesh ready` só lê. Conta todas as máquinas cujo perfil pede a malha, incluindo as degradadas ou por aprovar. `mesh status` retira-as do total esperado e por isso pode mostrar uma malha de três sem falhas quando devia haver quatro. `--expect` também deteta uma máquina que nunca chegou a entrar.

| Condição | Razões mais comuns |
| --- | --- |
| Há um gestor ativo para renovar e cortar | `coordinator_inactive` |
| Todas as máquinas estão prontas e aprovadas | `participants_missing`, `machine_*`, `identity_approval_required` |
| As `n × (n − 1)` direções estão provadas e dentro do prazo | `peer_group_mismatch`, `unsupported_scope`, `not_linked`, `unverified_link`, `renewal_overdue`, `grant_limits_renewal` |
| Cada destino pode cortar a origem sem passar por ela | `independence_unproven`, `control_path_undeclared`, `control_path_through_source` |
| Cada autorização CPA exigida está a ser renovada e pode ser revogada | `cpa_expiring`, `cpa_renewal_*`, `cpa_grant_revoked`, `cpa_revocation_unsupported` |
| Não há cortes por confirmar | `cuts_pending`, com a lista em `pendingCuts` |

A independência é a que o operador declara em [`controlVia`](../adapters/mesh/README.md#environmentsjson). O Fleet não descobre rotas. Um gestor instalado num dos participantes torna os cortes dessa máquina dependentes dela e a malha não fica pronta. Para o objetivo integral, o gestor e o emissor CPA têm de correr fora do conjunto que podem vir a cortar.

### Prova com quatro servidores T3 reais

O ensaio RC56 repetiu a malha com quatro servidores T3 v0.1.17 reais, isolados e descartáveis. **Correram todos no mesmo Mac. São quatro servidores, não quatro máquinas**, por isso a [matriz](#matriz-de-aceitação) não muda.

- As 12 direções aceitaram escrita e delegação a um agente ACP local, com 12 turnos em simultâneo.
- A retirada de um participante, ligado ou parado, preservou as outras seis. Elas aceitaram escrita, delegação e rotação.
- O participante retirado voltou com a mesma identidade e, no segundo caso, com os vínculos antigos em disco. Todas as escritas e religações foram recusadas.
- O corte interrompeu só os turnos da máquina retirada. Os de controlo terminaram, incluindo um no mesmo destino.

O ensaio encontrou um defeito e a correção está no adaptador. Ao reiniciar, o T3 0.1.17 [retoma sozinho](../adapters/mesh/README.md#cancelamento-na-revogação) os turnos que a paragem cortou. O adaptador não os atribuía ao autor. Alguns bloqueavam o corte e outros podiam passar despercebidos numa revogação dada como concluída.

### Expirar, renovar e cortar

| Situação | O que o gestor faz |
| --- | --- |
| Uma direção chega ao fim do prazo | Corta-a. As outras continuam |
| Uma renovação fica sem resposta | Volta a pedir a mesma renovação ao fim de um quarto do prazo que falta, entre 30 segundos e cinco minutos. Corta se o prazo acabar sem resposta |
| Um destino não confirma o corte | Deixa essa direção pendente e bloqueada. Tenta de novo de cinco em cinco minutos, uma de cada vez e depois das renovações |
| Uma máquina é retirada | Corta primeiro os três acessos que partem dela, que não precisam da sua resposta. A remoção fica em `cancellation_unconfirmed` até os restantes três serem confirmados. Depois, `fleet operation resume ID` conclui-a |
| Um pedido a um fornecedor fica por esclarecer | A malha entre as outras máquinas continua |

**Trabalho retomado antes do corte.** Se um destino estava parado quando a origem foi retirada, o T3 retoma o trabalho dessa origem logo que o destino volta. O corte só o apanha na tentativa seguinte do gestor, até cinco minutos depois. Para não esperar, corre `fleet operation resume ID` assim que o destino responder.

O T3 e o CPA são cortes separados. Com `cpa-revoke` em `mesh.supports` e o nome em [`FLEET_DAEMON_CPA_RENEW`](renewal.md#ativar), o gestor pede ao emissor a [revogação da geração](../adapters/mesh/README.md#autorização-cpa-na-retirada) quando a máquina é removida, substituída, posta em quarentena ou perde a aprovação. Uma drenagem simples só deixa de renovar. O estado fica em `cpa-revocation.json`, ao lado da base. Um corte por confirmar mantém-se entre gestores, mesmo que a máquina já não exista ou o nome saia da lista. Revogar o CPA de uma geração é definitivo. Para voltar a ter acesso é preciso criar outra.

Para ativar, declara as capacidades depois de as ensaiares: `"supports": ["renew", "preflight", "cpa-revoke"]`.

## Ligação persistente entre máquinas

[fleet_mesh_link.py](../scripts/mesh/fleet_mesh_link.py) mantém uma ligação TLS 1.3 mútua entre duas máquinas Linux, como serviço do utilizador. Uma escuta e a outra liga. Quem liga não precisa de portas de entrada, por isso serve a Linux Box 2 sem mexer na firewall. O trabalho corre nos dois sentidos. Só usa o `openssl` do sistema e Python 3.9 ou posterior com TLS 1.3. **Nada fica ativo sem `install --apply`.** O ensaio RC34 provou-a entre as duas Linux Boxes e indica o que falta. A partir da RC34, o programa acompanha o pacote. Com a RC33.3 usa `s=scripts/mesh/fleet_mesh_link.py` no checkout.

### Preparar

Em cada máquina, com o ID do ambiente T3 local. A pasta tem o nome do par e fica em `~/.config/fleet/mesh-link/PAR`.

```sh
umask 077; unset CPA_POOL_KEY
s="$HOME/.local/opt/fleet/current/libexec/fleet_mesh_link.py"
python3 -IB $s init --peer linux-box-2 --name linux-box-1 --environment-id ID_LOCAL > linux-box-1.json
```

Troca os dois documentos públicos por um canal de confiança e compara o `peerIdentity` que `configure` mostra. Não contêm segredos, mas quem os trocar escolhe em quem a máquina confia.

```sh
# Linux Box 1: escuta, só aceita o endereço da Box 2 e é o gestor
python3 -IB $s configure --peer linux-box-2 --peer-file linux-box-2.json --listen IP_BOX_1:18577 --source IP_BOX_2 \
  --serve t3=127.0.0.1:3773 --call t3=127.0.0.1:13773 --grant work-in,work-out,manage-out --days 30
# Linux Box 2: liga e aceita ser gerida
python3 -IB $s configure --peer linux-box-1 --peer-file linux-box-1.json --dial IP_BOX_1:18577 \
  --serve t3=127.0.0.1:3773 --call t3=127.0.0.1:13773 --grant work-in,work-out,manage-in --days 30 \
  --manage-t3 ~/.local/bin/t3 --manage-base ~/.t3 --run-index ~/.local/opt/fleet/current/adapters/mesh/fleet-mesh
# Nas duas: plano, instalação e estado
python3 -IB $s install --peer PAR
python3 -IB $s install --peer PAR --apply
python3 -IB $s health --peer PAR
```

`--manage-t3` e `--manage-base` exigem caminhos absolutos, que a shell expande. `install` escreve uma cópia do programa e as unidades `fleet-mesh-PAR.service` e, com `manage-in`, `fleet-mesh-PAR-manage.service`. Se a ativação falhar, repõe o estado anterior. Recusa ficheiros alterados por outros. Ativa `loginctl enable-linger` para arrancar com a máquina.

### Regras

| Tema | Comportamento |
| --- | --- |
| Identidade | Cada máquina gera uma chave por par. O certificado indica nome, geração e ambiente T3 e o par compara os três. Só essa chave assina os certificados de transporte |
| Destinos | `--serve` lista o que o par pode chamar, só em loopback ou socket local. Uma chamada leva o nome do serviço e nunca um endereço |
| Sentidos | `work-in` e `work-out` são trabalho do par para aqui e daqui para o par. `manage-in` e `manage-out` são a administração dos vínculos T3. Cada máquina aplica os seus |
| Prazo | Cada autorização dura até 90 dias. No fim, as chamadas ativas são cortadas. Sem nenhuma em vigor, a ligação fecha |
| Certificado de transporte | Dura 24 horas e é trocado sozinho quando falta um terço. `--leaf-hours` altera a duração |
| Rotação | O par grava o número do certificado mais recente antes de o aceitar e recusa os anteriores, mesmo dentro do prazo e depois de reiniciar. Uma chamada ativa pode continuar até cinco minutos |
| Revogação | `revoke SENTIDO` fica em disco, corta as chamadas ativas e espera pela confirmação do serviço. Só uma autorização posterior a repõe |
| Retoma | Volta a ligar com espera de 0,5 a 30 segundos e mantém a identidade. Uma chamada interrompida falha e nunca é repetida pela ligação |
| Supervisão | O systemd reinicia após 2 segundos e mata o processo se ele não der sinal em 20 segundos |

```sh
python3 -IB $s revoke --peer PAR work-in        # corte imediato deste sentido
python3 -IB $s authorize --peer PAR work-in --days 30
python3 -IB $s renew --peer PAR                 # trocar já o certificado
python3 -IB $s uninstall --peer PAR --apply     # conserva identidade e revogações, exceto com --purge
```

O operador consulta `python3 -IB "$s" health --peer PAR --json` nas duas máquinas após cada [atualização](install.md#ligação-persistente-em-linux), renovação ou revogação. A saúde do gestor é independente. Perder uma ligação não deve parar a gestão dos outros pares.

`health` termina com 0 se a ligação e todos os sentidos estiverem ativos, 3 se houver problemas e 4 se o serviço estiver parado. Mostra também o estado do par e avisa antes do fim de uma autorização.

A cópia do certificado anterior só é recusada depois de o par ver o novo. Até lá vale até ao fim do seu prazo. `confirmedByPeer` indica que o par já o viu. Se a chave de identidade for exposta, revoga os sentidos nas duas máquinas e recria a ligação com outra geração.

### Integrar no gestor Fleet

A máquina com `manage-out` corre o gestor. O `fleet-mesh` chega ao outro T3 por estas entradas em [`environments.json`](../adapters/mesh/README.md#environmentsjson). O adaptador e a CLI não mudam.

```json
{"identity": {"name": "box-2", "generation": 1, "provider": "local", "externalId": "box-2",
              "environmentId": "ID_BOX_2", "port": 13773},
 "t3": {"argv": ["/usr/bin/python3", "-IB", "PROGRAMA", "t3", "--peer", "linux-box-2"]},
 "runIndexCommand": ["/usr/bin/python3", "-IB", "PROGRAMA", "index", "--peer", "linux-box-2"],
 "linkUrl": "http://127.0.0.1:13773",
 "mcp": {"url": "http://127.0.0.1:13773/mcp", "tokenCommand": ["COMANDO_DO_OPERADOR"]}}
```

`linkUrl` é o endereço visto pela origem e `port` tem de coincidir com ele. Como cada máquina usa a porta local 13773 para o par, ambas as identidades ficam com `port: 13773`, apesar de o T3 escutar na 3773. `baseDir` fica de fora no ambiente remoto.

O processo de gestão aceita só os oito comandos que o adaptador usa. Vincula apenas os ambientes e endereços de `manage.links`, só mostra e revoga sessões de vínculos T3 e só apaga projetos de prova `fleet-mesh-*`. Revogar `work-in` não corta `manage-in`, para o gestor ainda poder retirar as sessões T3.

Há duas renovações independentes. O serviço troca o certificado de transporte. O `fleet daemon` renova a sessão T3 de cada sentido com [`sessionSeconds`](../adapters/mesh/README.md#policyjson).

### Limites

- Cada ligação tem duas máquinas e um percurso. Se quem escuta parar, as duas ficam sem ligação até ela voltar.
- Uma porta em `--call` fica acessível aos outros utilizadores da mesma máquina. O T3 continua a exigir autenticação.
- `manage-in` dá ao gestor autoridade para criar vínculos com acesso integral. Concede-o só à máquina que decide.
- Os endereços são fixos. Se o IP da tailnet mudar, corre `configure --replace`. Esta opção emite autorizações novas e anula revogações anteriores.
- Cada chamada nova faz um aperto de mão TLS completo. O T3 reutiliza as ligações HTTP, por isso o custo pesa sobretudo em rajadas.
- Não há serviço em macOS nem aviso automático. `health` precisa de quem o consulte.

## Matriz de aceitação

Cada linha representa a origem de uma operação. Cada coluna identifica o destino. As ligações pessoais foram observadas a 18 de dezembro e o ensaio entre fornecedores a 19 de dezembro de 2026. As duas VMs são alvos do piloto.

| Origem → destino | Mac | Ryzen | Anthropic | OpenAI |
| --- | --- | --- | --- | --- |
| Mac | — | Listado | Por provar | Por provar |
| Ryzen | Listado | — | Por provar | Por provar |
| Anthropic | Por provar | Por provar | — | Delegação via CPA |
| OpenAI | Por provar | Por provar | Delegação via CPA | — |

Com `n` ambientes há `n × (n − 1)` direções. Ao adicionar o quarto, são precisas mais seis. Das doze, duas aparecem no T3 como acessíveis com âmbito integral e expiração em janeiro de 2027. Duas direções passaram a prova de delegação em simultâneo no mesmo par descartável já encerrado. As doze exigem validação com as identidades da frota efetiva e uma tarefa completa. O emparelhamento de leitura do Desktop e um turno iniciado dentro da VM não satisfazem essa prova.

## Como validar uma direção

1. Confirmar identidade, geração, transporte privado e destino efetivo. Atribuir endereços e portas independentes por ambiente e serviço. Testar duas sessões simultâneas sem cruzar tráfego.
2. Verificar no T3 a autorização da origem para o destino, o âmbito efetivo e a validade. Tratar o primeiro vínculo, a reconexão e a renovação como três operações. Se a interface exigir escolha pessoal, apresentar a ação e manter o vínculo pendente.
3. Enviar uma tarefa sintética única para um projeto isolado no destino. Exigir o ID do ambiente esperado, um marcador aleatório e a confirmação de uma escrita inofensiva limitada ao projeto de teste. Recolher e apagar o marcador. Uma leitura ou um simples teste de rede são insuficientes.
4. Registar hora, geração, âmbito, validade, resultado e latência. Testar o sentido inverso de forma independente. Identificar chamadas pelo ID de origem e limitar saltos para impedir delegações circulares.
5. Renovar antes de expirar e repetir a prova. Revogar e confirmar a rejeição do acesso antigo, incluindo quando o nó estava ausente e reaparece. Testar que os outros pares continuam operacionais.

A malha é lógica. Uma ponte pode transportar tráfego. A autorização A → B não cria por si só B → A ou A → C. Com acesso integral, um agente em B pode usar recursos de B. Testar o impacto de uma segunda ligação B → C antes de admitir máquinas pessoais. Se um destino obrigatório estiver indisponível, a matriz mostra a lacuna. Bloquear os caminhos afetados e impedir que uma nova máquina seja anunciada como pronta enquanto faltar um vínculo exigido.

## Limite de confiança

Uma VM comprometida com execução integral no Mac ou no Ryzen pode atuar com os direitos do agente remoto e alcançar dados acessíveis a esse agente. Também pode tentar usar as restantes ligações. A rede privada protege o transporte e não elimina este risco. O âmbito T3 não implica por si só privilégios de administrador do sistema operativo.

- Separar a autoridade de admissão e o corte de emergência das identidades que recebem tarefas. Uma máquina admitida não pode aprovar outra, mudar a política ou anular a própria revogação.
- Exigir autorização individual revogável por direção, validade limitada e rotação. Verificar a granularidade realmente suportada pelo T3 e pelo transporte. Se faltar controlo equivalente, bloquear a entrada de máquinas pessoais e registar a limitação.
- Manter chaves pessoais, credenciais administrativas e material de emparelhamento fora das imagens, perfis, registos e tarefas. Usar referências e credenciais temporárias por finalidade.
- Na retirada, bloquear novas sessões, invalidar ligações nos dois sentidos, terminar sessões abertas, fechar pontes e retirar o nó. Manter a geração revogada e testar que o regresso do nó antigo não recupera o acesso. Confirmar a revogação no destino mesmo se a origem estiver desligada.

**Ordem do piloto.** Dois ambientes descartáveis com dados sintéticos, depois duas clouds distintas, por fim o Mac e o Ryzen com autorização para a política concreta. Antes do último passo, simular comprometimento, queda do coordenador e perda do Mac. O corte independente tem de travar novos acessos e terminar os ativos sem depender da colaboração da VM.
