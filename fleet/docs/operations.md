# Operar o piloto Fleet

[Início](../README.md) · [Perfis](cli-and-profiles.md) · [Compatibilidade](compatibility.md)

Para separar a execução do pedido ao CPA do processo T3, consulta [inferência externa e confirmação do texto](inference.md).

## Execução e recuperação

O [serviço persistente](service.md) supervisiona o gestor local e pode retomar a titularidade após o prazo de falha. A instalação da CLI só fornece o utilitário. A ativação é separada.

- A [renovação CPA](renewal.md) e a [reposição da reserva de recibos](transport-reserve.md) são opcionais e independentes.
- [Comandos e threads T3](workloads.md) partilham a reserva por máquina e têm recibos por ID.
- [Inventário](inventory.md) e [executor](executor.md) têm ativações independentes. A [instalação por utilizador](install.md) suporta reversão.
- [Checkpoint](checkpoint.md) guarda uma cópia independente. O [adaptador de reserva cloud](../adapters/cloud-standby/README.md) precisa de uma imagem preparada e de um canal privado.

## Laboratórios RC32

A prova de perda da VM usa o executável fixado no ensaio e uma reserva separada. Após uma tentativa de envio, conserva os recibos e usa apenas a leitura. Um corte sem confirmação não permite nova submissão. Para a [substituição do executor](transport-reserve.md#substituição-da-reserva-executora-rc32), confirma a exclusão na fila antiga antes de considerar o sucessor ativo. Se a fila não responder, o estado continua incerto.

O [emissor partilhado](renewal.md#estado-no-emissor-partilhado) distingue indisponibilidade temporária de divergência de identidade. Esta última exige reconciliação pelo operador antes de retomar. Para o [arranque automático da Anthropic](cloud-bootstrap.md), o [adaptador da prova cloud](../adapters/lab/README.md) tem uma autorização separada que só permite a leitura do catálogo.

## Primeiro ensaio sem contas

Compila com Go 1.23 ou posterior. O coordenador usa Python 3 e o módulo SQLite da biblioteca padrão. Os adaptadores de cloud usam também `uv` e o Mac Chrome. Corre estes comandos na raiz do Fleet.

```sh
go build -trimpath -o bin/fleet ./cmd/fleet
bin/fleet profile show development
bin/fleet create anthropic --profile development --dry-run
bin/fleet create anthropic --name a --simulate --request-id a1
bin/fleet create openai --name b --simulate --request-id b1
bin/fleet add local --name c --simulate --request-id c1
bin/fleet add ssh user@host.example --name d --simulate --request-id d1
bin/fleet mesh verify --simulate --request-id proof1
bin/fleet mesh status --simulate
bin/fleet remove d --generation 1 --simulate --request-id retire1
bin/fleet mesh status --simulate
```

O plano real mostra os obstáculos da máquina atual. A simulação usa quatro ambientes fictícios. Na primeira passagem, a matriz tem 12 direções antes da remoção e seis depois. Reutilizar o mesmo ID devolve a operação guardada. Para outro ensaio, escolhe nomes e IDs novos ou usa um HOME temporário privado com caminho físico absoluto. A simulação persiste entre invocações.

```sh
bin/fleet create auto --simulate --name retry --request-id retry1 --fault lost-reply
bin/fleet operation get retry1 --simulate
bin/fleet operation resume retry1 --simulate
```

O primeiro comando termina com código 5. A resposta perdeu-se depois de o fornecedor simulado criar o recurso. A retoma consulta o recibo pelo ID da etapa. O estado do fornecedor vive numa segunda base SQLite para que sobreviva à interrupção do coordenador.

## Ensaio simultâneo de dois ambientes

O ensaio de 20 de dezembro passou com os dois fornecedores. O supervisor de teste executa operações reais com as subscrições do operador. Requer a política privada abaixo, autorização explícita dos dois adaptadores e dos perfis `pilot` e `openai-task`, uma vaga por fornecedor e o Chrome autenticado no Mac. Na raiz da configuração OpenAI define `modelLabel` com o nome e esforço selecionados no perfil. No destino OpenAI ativa `sampleHTTP` e `archiveTask`. Ativa `fetchT3` apenas se autorizares a transferência do pacote oficial. Cada nome tem de estar livre na geração 1.

Com admissão do Mac e as configurações preparadas, executa uma só vez na raiz do projeto, substituindo `SUFIXO` por 4 a 16 letras minúsculas ou algarismos.

```sh
umask 077
~/.agents/bin/agent-home fleet run -- uv run --quiet --with mcp==1.30.0 python -IBu scripts/live_cloud_pair.py --execute SUFIXO </dev/null
```

O coordenador serializa as operações. O teste mantém o processo T3 da Anthropic ativo durante a tarefa Codex. Depois do turno verifica a identidade Linux do processo inicial, incluindo o instante de criação em ticks, e o HTTP local antes de lhe enviar SIGTERM. A interrupção é uma sonda exclusiva do teste, fora da CLI. O Fleet executa a recuperação e os dois arquivos. As provas vêm das respostas dos modelos. Não há rede entre as VMs nem controlo do estado físico por parte do fornecedor.

Um arquivo comprovado mantém a reserva. Se uma etapa ficar incerta, consulta a operação original e o diário privado antes de decidir o seguimento. Não lances outra cópia para recuperar uma medição. O supervisor recusa a reutilização dos nomes e não instala serviços nem altera a política.

## Política para operações reais

O Fleet procura `~/.config/fleet/policy.json` no HOME do coordenador. Usa uma pasta privada 0700 e ficheiros 0600, fora de um checkout, sem ligações simbólicas. A ausência de política permite a consulta e o planeamento. Não há orçamento, perfis, adaptadores ou identidades aprovados por omissão.

Exemplo deliberadamente inativo para uma máquina local. Os valores de exemplo não concedem acesso.

```json
{
  "version": 1,
  "budgetCents": 0,
  "profiles": {"pilot": "sha256:SUBSTITUIR"},
  "providers": {
    "local": {
      "path": "/opt/fleet/adapters/host/fleet-host",
      "sha256": "SUBSTITUIR",
      "mode": "automatic",
      "limit": 1,
      "costCents": 0,
      "supports": ["tool:git", "t3"]
    }
  },
  "hosts": {},
  "trusted": {}
}
```

1. Revê o código e o [perfil mínimo](../examples/pilot.yaml). Obtém o digest do perfil com `bin/fleet profile show pilot --file examples/pilot.yaml`. O resumo inclui a herança resolvida. Quando o perfil pede a revisão `approved`, define também `revision` com o SHA Git aprovado na raiz da política.
2. Usa `bin/fleet adapter digest "$PWD/adapters/host/fleet-host"`. O valor hexadecimal abrange o executável, o módulo Python e a sonda. Nos adaptadores cloud abrange também os módulos Python do pacote. Para executáveis autónomos é o SHA-256 do ficheiro. Revê novamente ao atualizar. O intérprete, bibliotecas e configuração do sistema continuam na base de confiança.
3. Configura [hosts.json](../adapters/host/README.md) e confirma a identidade com `bin/fleet discover local --name trial`. Para SSH usa `discover ssh user@host.example --name trial` e fixa previamente a chave do servidor no ficheiro privado. Compara os IDs com uma fonte de confiança independente. Em `hosts.trial` da política fixa `externalId`, `environmentId` e `port` do T3 existente.
4. Faz `bin/fleet add local --name trial --file examples/pilot.yaml --dry-run`. Depois de autorizado, substitui `--dry-run` por `--request-id trial1`. Usa `inspect trial --managed` para ver a geração. A integração escreve um marcador. Uma segunda aplicação do mesmo perfil a uma máquina pronta verifica o estado sem repetir o bootstrap.
5. Para um ensaio reproduzível com um T3 descartável corre `python3 -B scripts/smoke_host.py /caminho/para/t3`. O script cria o próprio HOME, cria a política de teste, usa apenas loopback e fecha o servidor no fim.

A admissão usa o custo declarado por recurso e o limite simultâneo do fornecedor. Custo ausente bloqueia. As criações da [reserva automática](warm.md#orçamento) têm ainda de caber no orçamento das últimas 24 horas. Libertar uma máquina devolve a vaga e mantém a criação nessa janela. O Fleet não consulta faturas nem contabiliza turnos avulsos. `auto` só considera fornecedores automáticos compatíveis com vaga e prefere o menor custo, com desempate pela Anthropic. Um fornecedor assistido exige seleção explícita.

## Capacidades reais

| Componente | Evidência disponível | Limite |
| --- | --- | --- |
| [Local e SSH](../adapters/host/README.md) | Mac com T3 descartável e testes de transporte sintético | Requer T3 existente. Só aplica o Agent Home existente. A sonda verifica executáveis, sem provar login nos agentes. |
| [Anthropic](../adapters/anthropic/README.md) | Criação, configuração, verificação e recuperação reais. Arquivo assistido | Precisa do perfil autenticado e de uma imagem preparada. T3 escuta em loopback. Ações com envio consomem turnos. |
| [OpenAI](../adapters/openai/README.md) | Preparação, verificação e arquivo de uma tarefa real | Usa `openai-task` do ficheiro piloto. `task_verified` prova o turno. Por omissão o servidor para no fim da preparação. A [recuperação explícita](../adapters/openai/README.md#recuperação-pela-cli) exige uma tarefa criada com `preserveState` e `archiveTask`, a capacidade `recover` e a geração exata. |
| [Malha](../adapters/mesh/README.md) | CLI Linux, dois T3 reais, prova MCP e revogação em rede descartável | Requer transporte, credenciais MCP e concessões privadas aprovadas. A admissão dos dois ambientes no teste foi sintética. |

Na OpenAI, `interrupted_run` protege contra uma nova chamada automática do T3. A opção `resumeInterrupted` permite o relançamento com trabalho pendente e exige que a aplicação trate duplicações. Ver resultado e limites do RC3.

O primeiro ensaio real usou uma sessão por fornecedor. Para repetir apenas a prova de um ambiente isolado, usa `bin/fleet verify NOME --generation N --request-id ID`. Exige uma identidade conhecida e um perfil sem pares ou integrações externas. Na Anthropic consome um turno. Na OpenAI relê o recibo existente. Antes de repetir qualquer passo consulta a operação e confirma se houve envio.

Para verificar o contrato da CLI com ambos os adaptadores sem contas, corre `python3 -B scripts/smoke_cloud.py`. A CLI usa o protocolo real e os diários privados num HOME descartável. As páginas do Claude e do Codex são simuladas. O teste cobre repetição sem novo envio, recuperação da Anthropic e confirmação manual da retirada.

Usa as chaves de fornecedor `ssh`, `anthropic` ou `openai` com a mesma estrutura de `local` e a configuração privada do respetivo guia. Para testar o plano mínimo usa `bin/fleet create anthropic --file examples/pilot.yaml --dry-run`. O comando sem ficheiro usa os perfis embutidos. Na cloud a sincronização do Agent Home pertence ao [verificador de integrações](../adapters/integrations/README.md). Nunca removas um requisito obrigatório para declarar um perfil pronto.

Os nomes em `supports` incluem `tool:git`, `agent:claude`, `t3`, `agentHome`, `recover`, `desktop`, `transport:tailscale` e `cpa:work`. Indicam capacidades declaradas. A sincronização do Agent Home na cloud, o Desktop obrigatório, o transporte ou o CPA exigem ainda um verificador externo aprovado em `integrations` com `path` e `sha256`. Recebe uma chamada JSON v1 com ação `integrations`, identidade e perfil resolvido. Deve devolver `status: ok`, `verified: true`, `version: 1` e os mesmos `environmentId`, `externalId` e `bootId`. O verificador confirma o acesso ao serviço e a configuração. Uma inferência real exige uma prova separada. A rede e o emparelhamento têm de existir.

## Ligações e retirada

O perfil `private-pair` acrescenta um grupo com âmbito `full-access`. O transporte tem de existir. Fixa o driver em `mesh.path` e `mesh.sha256`. Quando a identidade estiver comprovada, a entrada `trusted.NOME` exige o valor exato `GERAÇÃO:ENVIRONMENT_ID`. Uma nova geração exige aprovação própria. Cada par do mesmo grupo precisa de duas concessões, uma em cada sentido, no [ficheiro privado da malha](../adapters/mesh/README.md). O operador fornece os comandos que obtêm os tokens. O Fleet não os passa na linha de comandos.

- Com `renew` em `mesh.supports`, o gestor tenta a rotação no último quarto da validade, até cinco minutos antes do fim. A janela tem de exceder um minuto. O prazo da concessão limita a rotação. Sem extensão possível, a concessão continua a terminar no prazo original. O gestor tenta revogar no último minuto e precisa de alcançar o destino. Uma operação de malha incerta exige reconciliação.
- `mesh status` lê o estado gravado. `mesh reconcile` cria ligações em falta e revoga as que saíram do âmbito. `mesh verify` escreve e remove um projeto de prova por direção elegível. Só contam vínculos com prazo válido, sessão rastreável e prova de escrita. Compara sempre o número esperado com os ambientes efetivamente autorizados.
- `drain NOME` tira o ambiente da malha. `remove NOME --generation N` retira o marcador de uma máquina própria. `destroy NOME --generation N` trata uma sessão gerida. Estas mutações também usam um ID estável. Não há recolha implícita dos ficheiros de trabalho.
- Com um documento individual do fornecedor, seguir a conferência de libertação ou cobrança. A pré-visualização não altera o estado. Depois da primeira gravação o estado exige a versão 14. Preparar previamente o gestor e as réplicas compatíveis.
- Perante `archive_unconfirmed`, `operation resume ID` só consulta o estado de arquivo da sessão ou tarefa original. Não volta a clicar nem a enviar pedidos à VM. Nos dois fornecedores, tanto o arquivo confirmado como `archive_manual` com a identidade correta deixam a reserva em `cleanup_pending`. Só depois de confirmar externamente a libertação do recurso usa `operation confirm-release ID_DO_DESTROY --generation N --external-id ID_EXTERNO`. Fica registada uma declaração do operador. A candidata RC90 exige uma única retirada, geração e ambiente válidos, recurso inequívoco, ausência de trabalho ativo e vínculos removidos. Recusa reutilizar a identidade de um recurso já liquidado quando essa identidade consta do registo. Uma confirmação de libertação não preenche a cobrança.

## Operação e falhas

Na reserva, consultar `fleet warm status` antes de intervir numa paragem de T3. A decisão [`repair` da RC83](warm.md#reparar-no-mesmo-arranque) requer adesão explícita do adaptador. Uma mensagem sem confirmação não prova uma paragem. Conservar o diário e conferir os recibos antes de qualquer novo pedido.

O estado fica em `~/.local/state/fleet/live` e `~/.local/state/fleet/simulation`. Usa disco local. A base SQLite contém um documento limitado a 16 MiB. Por omissão há um coordenador local. A [reserva do gestor](#reserva-do-gestor) permite trocar de coordenador mantendo uma única base de inventário. A [réplica do inventário](#réplica-do-inventário) é opcional. O histórico não tem compactação automática. A [eleição de reserva](inference.md#recuperação-autónoma-por-execução) usa um diário independente por execução de inferência. O bloqueio transacional serializa as reservas locais. Cada efeito grava a intenção antes de invocar o processo. Se o processo morrer com efeito pendente, a expiração do bloqueio de oito minutos assinala incerteza.

`--enqueue` submete sem executar. `daemon start --once` dá uma passagem à fila. `daemon start` fica em primeiro plano, com 30 segundos entre ciclos, e `daemon status` indica o último ciclo. Nenhum serviço é instalado. Ao fim de cinco minutos uma máquina pronta ou degradada volta a ser observada. A observação na cloud pode precisar do Mac. Perder visibilidade degrada a máquina e preserva os vínculos ainda autorizados. Na reconciliação, a aproximação do fim da concessão provoca o corte. Uma nova ligação exige autorização posterior. O processo tem de estar ativo e alcançar o destino para confirmar esse corte.

Nas sondas periódicas, só um perfil com `autoRecover` e uma observação explícita de `t3_stopped` na mesma identidade desencadeiam reparação. No parque próprio o gestor de serviços configurado tem de confirmar a paragem. A recuperação da conversa com cópia externa do R7 continua uma experiência separada. A substituição de VMs não está ativa.

Na RC74, `fleet wake NOME` na Anthropic passa a prever uma recuperação condicional se o perfil tiver `autoRecover`. A indicação `rebooted` ou um identificador de arranque diferente invalida as provas das ligações anteriores. O gestor só volta a aceitar a máquina após verificar o T3, as integrações exigidas e as direções da malha. Uma nova divergência de identidade impede a admissão. A [reserva a pedido](warm.md#acordar-a-pedido-na-anthropic) exige uma autorização adicional na política.

Usa `operation get ID` para consultar, `operation resume ID` para prosseguir e `operation cancel ID` antes do primeiro efeito. Um resultado incerto de criação ou adoção permite apenas consultar o registo correspondente antes de avançar. Os restantes efeitos ambíguos podem exigir conferência manual. Não apagues a base nem uses outro ID para forçar uma repetição.

## Reserva do gestor

Usa este modo quando o agendador pode desaparecer mas há uma máquina independente que conserva a fila, a política e os adaptadores. Nessa máquina, a **autoridade**, o Fleet guarda a base em disco local e executa os ciclos pedidos pelo agendador. A reserva observa a base nessa mesma máquina. O agendador pode correr noutro computador. A [recuperação de inferência](inference.md#recuperação-autónoma-por-execução) continua a ter configuração própria.

### Configurar

1. Escolhe uma autoridade com acesso aos recursos de que precisa. Usa a mesma versão do Fleet nos dois lados. Começa com um HOME privado e uma fila vazia ou interrompe o gestor antigo e verifica que não há operações em curso. Não uses SQLite numa partilha de rede. A primeira escrita associa o inventário ao ID do gestor. Tirar a secção ou alterar o ID bloqueia esse inventário. Evita versões antigas da CLI que desconhecem esta proteção.
2. Na política privada da autoridade, mantém os perfis, limites, verificadores e fornecedores aprovados. Acrescenta `"manager": {"id": "lab", "failoverSeconds": 60}`. O intervalo admitido é de 3 a 3600 segundos. Escolhe uma margem que cubra as pausas de disco e rede. Os seis segundos do ensaio servem para injetar falhas.
3. Na autoridade, arranca `fleet daemon watch` como processo independente. Aguarda pelo primeiro titular e só assume o controlo após inatividade. Para o mesmo computador, usa `fleet daemon start` noutro processo com a mesma política. Para um agendador remoto, segue o exemplo abaixo.
4. Submete os pedidos na autoridade com IDs estáveis. Neste modo, os pedidos de execução e `operation resume` entram na fila mesmo sem `--enqueue`. O código 3 com estado `queued` indica que o pedido está guardado. Consulta `fleet operation get ID`. A anulação de um pedido ainda sem efeitos e a confirmação manual de libertação mantêm as verificações habituais.
5. Consulta `fleet daemon status --json` em qualquer lado. `role` identifica o titular atual, `epoch` conta as eleições e `pulse` conta os sinais da época, começando em 1. `active` é uma indicação baseada na hora da autoridade. A eleição usa o tempo monotónico do observador. O valor `lastTick` indica o último sinal, não a conclusão do trabalho.

### Agendador remoto

No computador principal usa um HOME dedicado com uma política de versão 1. Define o mesmo ID e intervalo, o caminho absoluto de um executável privado de transporte e o SHA-256 devolvido por `fleet adapter digest CAMINHO`.

```json
{
  "version": 1,
  "manager": {
    "id": "lab",
    "failoverSeconds": 60,
    "path": "/opt/fleet/bin/manager-transport",
    "sha256": "<64 algarismos hexadecimais>"
  }
}
```

O transporte envia o stdin sem alterações e devolve apenas o stdout de `fleet manager-io` na autoridade. Exemplo para um destino SSH previamente autenticado, com o utilizador e o HOME corretos. Adapta o destino e os caminhos antes de calcular o resumo.

```sh
#!/bin/sh
exec /usr/bin/ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oForwardAgent=no \
  -oClearAllForwardings=yes -- fleet-authority /opt/fleet/bin/fleet manager-io
```

Usa um canal privado autenticado com o comando remoto fixo. O ID seleciona a frota e não autentica o cliente. O transporte precisa de chamadas concorrentes, uma por sinal e outra para o ciclo. A CLI limita a espera pelo ciclo remoto a 30 minutos. Não registes as mensagens. O protocolo aceita aquisição, sinal, ciclo, libertação e consulta de estado. Não aceita caminhos, pedidos de adaptador nem substituição do inventário. O cliente remoto recusa gerir uma fila local alternativa. Executa `fleet daemon start` no principal. A CLI não instala nem ativa serviços do sistema.

### Durante a falha

O titular renova o sinal a cada terço do intervalo, mesmo durante uma chamada lenta. A reserva mede um intervalo completo sem alteração do titular, época ou contador. Uma transação compara novamente os três valores e elege um único sucessor. Uma reserva reiniciada começa de novo a medir. Outra reserva pode substituir a primeira se esta falhar. O principal antigo não pode renovar, iniciar uma etapa ou libertar o sucessor. A paragem deliberada que liberta a titularidade deixa o observador à espera. Para devolver o controlo, para o titular de forma ordenada, confirma a libertação, volta a armar um observador e inicia o principal. `--once` limita a execução a uma passagem, que pode terminar com trabalho pendente.

- Uma operação interrompida entre etapas regressa à fila na mesma geração. O executor que já tinha autorização pode depositar uma única resposta para a chamada pendente com a mesma chave e reserva de execução. Só o titular valida a resposta e avança. A configuração, identidade, custo, capacidade e concessões continuam sujeitos às verificações do Fleet.
- Enquanto falta o recibo de um executor em curso, o gestor aguarda até ao fim da reserva original de oito minutos. Isto pode atrasar toda a fila. A expiração só autoriza a consulta previamente suportada pelo adaptador, como `lookup`, `check_archive` ou `check_recovery`. Sem consulta segura, a operação fica em `uncertain`. Um recibo explicitamente ambíguo também não desencadeia uma repetição automática. O arquivo cloud continua a exigir prova separada de libertação.
- Uma falha no canal pode deixar o ciclo em curso na autoridade até à eleição. Se também morrer o executor, um efeito sem recibo pode exigir reconciliação manual. Sem uma réplica independente, perder a base da autoridade impede a retoma. Os browsers, credenciais e serviços disponíveis apenas no principal continuam a depender dele.

### Recuperar o transporte no gestor

Opcional. Sem a variável `FLEET_DAEMON_TRANSPORT_HOME`, o gestor funciona como antes. Com ela, o processo que detém a titularidade reconcilia os pedidos de [transporte](transport.md) indicados pelo operador. Assim, uma reserva promovida recupera os recibos depois de perder o coordenador.

1. Prepara uma pasta de transporte privada na máquina da reserva, com as regras de `$FLEET_TRANSPORT_HOME`. Copia `policy.json` e `endpoints.json` de uma origem fiável. A reserva de cada destino tem de chegar à fila de execução sem passar pelo coordenador perdido.
2. Cria `recovery.json` com `0600`. A lista enumera os pedidos em curso e não depende da política. Uma concessão na política não implica que o pedido tenha sido enviado. São aceites até 256 IDs distintos e não são aceites outros campos.

   ```json
   {"version": 1, "requests": ["req-1", "req-2"]}
   ```

3. Exporta `FLEET_DAEMON_TRANSPORT_HOME` com o caminho absoluto dessa pasta e arranca `fleet daemon watch` ou `fleet daemon start [--once]`. É obrigatório configurar `manager` na política. Sem essa secção, `daemon start` recusa a variável com código 3.

Antes da eleição, o Fleet valida a pasta, a lista, a política e os destinos sem consultar nenhuma fila. Uma configuração inválida termina com código 3 antes de pedir a titularidade. A passagem só corre depois de `daemon start` obter a titularidade ou de `daemon watch` ser promovido. Repete-se antes de cada ciclo do gestor. Em cada pedido da lista:

- Sem diário local, usa `transport restore`, uma consulta à reserva pelo ID e pelo resumo. A concessão tem de fixar `payloadSha256`.
- Com o pedido já terminado, lê apenas o diário.
- Com a reserva como autoridade, consulta o estado.
- Um envio ambíguo, um pedido ainda associado à principal ou uma revogação não confirmada passam por `transport recover`. Este passo pode repetir na reserva o cancelamento de uma revogação já registada.

O Fleet nunca envia `submit` nem `take` e nunca cria concessões. O resultado fica em `recovery-status.json` nessa pasta, escrito pelo Fleet com `0600`.

| Resultado | Exemplos | Comportamento |
| --- | --- | --- |
| `blocked` | Pasta, lista ou política inseguras, quarentena, `policy_divergent` (a concessão do mesmo ID indica outra concessão, destino ou resumo), `restore_conflict`, `restore_requires_pinned_grant` | O gestor liberta a titularidade e termina com código 3 e `transport_recovery_blocked`. Tal como numa paragem deliberada, o observador fica à espera. |
| `uncertain` ou `failed` | Pedido ausente na reserva (`restore_unconfirmed`), reserva inacessível, pasta ocupada | Sem `--once`, o gestor continua e repete a passagem no ciclo seguinte. Com `--once`, liberta a titularidade e termina com código 5 e `transport_recovery_uncertain`. |

Um pedido ausente fica sem diário. `ops/ID.restore` bloqueia `send` com `restore_pending` até um `restore` confirmar o pedido ou o operador o reconciliar. Para repetir o trabalho, usa uma nova concessão e um novo ID.

Os sinais da titularidade correm numa rotina independente. Uma chamada lenta à fila não os atrasa. Antes de cada pedido, a passagem verifica se a titularidade foi confirmada há menos de dois terços do intervalo. Se não foi, interrompe a passagem. Uma chamada já iniciada termina dentro do limite do adaptador, de 60 s no máximo. A espera pelo bloqueio da pasta vai até 30 s. Estas chamadas só leem a fila, exceto o cancelamento já registado. Com um agendador remoto, a recuperação corre no processo local que detém a titularidade e usa o ambiente desse processo. `fleet manager-io` nunca a executa.

## Réplica do inventário

Ativa este modo para continuar a gerir a frota se perderes a autoridade e a sua base SQLite. O RC11 demonstra o mecanismo com dois diretórios privados. Para tolerar a perda física do Ryzen, coloca a reserva **noutra máquina**, com disco e alimentação independentes. O processo de reserva precisa de continuar ativo sem SSH para a origem.

### Preparação

Usa a mesma versão da CLI em ambos os lados. Prepara um HOME dedicado na reserva, sem inventário anterior. Instala antecipadamente os adaptadores, a política de perfis e custos, as aprovações de identidade e os acessos estritamente necessários. A réplica transporta o documento privado de gestão completo, incluindo identificadores, operações e recibos. Mantém o transporte autenticado e privado entre dois administradores de confiança. Não guardes os pedidos em logs. Uma máquina autorizada a replicar pode fornecer ordens à reserva.

Acrescenta estes campos às políticas privadas de versão 1. Usa um identificador exclusivo para cada par e o mesmo prazo em ambos. O caminho de transporte pertence a `replica`. A configuração de `manager` de cada autoridade é local, sem `path`. Um agendador remoto do RC10 pode continuar a pedir ciclos à origem.

Na reserva, por exemplo, usa

```json
{
  "manager": {"id": "pool", "failoverSeconds": 60},
  "replica": {"id": "pool-pair-one", "site": "reserve"}
}
```

Na origem, usa

```json
{
  "manager": {"id": "pool", "failoverSeconds": 60},
  "replica": {
    "id": "pool-pair-one",
    "site": "source",
    "path": "/opt/fleet/bin/send-replica",
    "sha256": "<resumo do executável de transporte>"
  }
}
```

O executável remete uma mensagem por stdin para `fleet replica-io` na reserva. Só o comando remoto escolhe a política e o ficheiro de destino. Exemplo para um destino SSH previamente autenticado e restrito a este comando, com o HOME correto

```sh
#!/bin/sh
exec /usr/bin/ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oForwardAgent=no \
  -oClearAllForwardings=yes -- fleet-reserve /opt/fleet/bin/fleet replica-io
```

Revê o executável e fixa o resumo de `fleet adapter digest /opt/fleet/bin/send-replica`. O resumo verifica o executável local. A autenticação do destino cabe ao transporte. Não reutilizes um canal com acesso público ou uma cópia do SQLite num volume de rede.

### Arranque e recuperação

1. Para o gestor anterior de forma ordenada e verifica se há trabalho em curso. Na origem, corre `fleet replica seed` uma única vez. Recusa um titular ativo, operações em execução ou uma reserva já inicializada. A fila em espera passa para a reserva. A conversão para o documento de versão 2 impede a abertura por binários antigos. Tirar a configuração ou trocar os papéis não desativa esta proteção.
2. Confirma `fleet replica status --json` nos dois lados antes de arrancar. O par e a revisão devem coincidir. Na reserva inicia `fleet daemon watch` e na origem inicia `fleet daemon start`. Uma paragem ordenada liberta a titularidade e não desencadeia a promoção. A deteção pressupõe que existiu um titular.
3. Submete ordens na origem. Cada mudança fica primeiro registada localmente como pendente. A reserva exige a revisão seguinte e o SHA-256 do documento anterior. A origem só avança depois da confirmação do conteúdo exato nos dois discos. Se a comunicação falhar, verifica a reserva. Antes da promoção, `fleet replica sync` na origem reconcilia apenas a revisão pendente. O mesmo documento pode ser confirmado de novo sem repetir o efeito. Não uses outro ID de pedido.
4. Se a origem desaparecer, a reserva espera o prazo completo sem alterações do titular, época, contador ou revisão. Compara os valores na transação que a promove. Consulta `fleet replica status --json` na reserva e confirma `promoted: true`. A revisão identifica a última cópia recebida. A época identifica o novo gestor. A partir daqui dirige as ordens à reserva. O antigo emissor fica bloqueado mesmo após a paragem do sucessor.
5. O novo gestor valida os recibos disponíveis. Uma chamada pendente sem recibo só admite uma consulta segura quando o adaptador a suporta. Sem prova, fica em `uncertain`. Um processo já autorizado pode ainda terminar durante uma partição. Verifica o fornecedor antes de resolver um efeito incerto.

### Reconstruir a reserva após uma promoção

Usa `fleet replica rebuild` apenas na reserva já promovida. O processo que provisiona a nova máquina tem de garantir uma base vazia e um canal autenticado para esse destino. No RC14 o controlador trata desses passos automaticamente.

1. Confirma a promoção, isola a origem perdida e termina o gestor promovido de forma ordenada. Podem existir pedidos em fila. A CLI recusa um titular ativo ou uma operação em execução.
2. Mantém o mesmo gestor e prazo nos dois lados. Escolhe um identificador de par novo e exclusivo. Configura a nova VM com `replica.site` igual a `reserve` e o novo `replica.id`. Na VM promovida mantém a base original, muda `replica.site` para `source`, usa o novo `replica.id`, define `replica.replaces` com o ID do par anterior e fixa `path` e `sha256` do novo transporte.
3. Executa `fleet replica rebuild --json` na VM promovida. O Fleet verifica a promoção do par indicado, consulta o destino e muda o par numa transação local. A nova cadeia começa na revisão 1, preservando a época, o inventário e a fila. A política antiga deixa de abrir a base. Uma origem com `replaces` recusa `seed`.
4. Se a confirmação se perder após a mudança local, usa `fleet replica sync` com a nova política para confirmar exatamente a mesma revisão. Não apagues nenhuma base nem voltes a inicializar o par. Confirma par, revisão e época com `fleet replica status --json` antes de iniciar `fleet daemon watch` na nova reserva e `fleet daemon start` na origem.

### Proteção automática da reserva

Com o [plano opcional `protection`](../adapters/standby/README.md) na política de uma reserva passiva, inicia `fleet daemon watch` como habitualmente. O plano autoriza uma única substituição para um novo par. Sem esse plano mantém-se o procedimento anterior.

Uma reserva pode já ter o seu próprio plano para criar a sucessora. `daemon watch --notify-ready` só emite `fleet-watch-ready` depois de ler a réplica passiva e entrar na espera pela eleição. Uma transição já iniciada não autoriza novo aviso. A prova RC27 encadeia dois planos independentes.

Após confirmar a perda da origem, o observador promove a réplica, reconcilia os recibos e bloqueia a execução da fila na mesma transação. Pede ao adaptador a criação e a configuração da VM. Em seguida reconstrói a réplica, verifica a primeira revisão, solicita o arranque do observador e confirma o estado remoto antes de retomar o trabalho. A política local permanece intacta. A base guarda o par em uso e a etapa da transição. O plano e os identificadores de aprovisionamento ficam no lado promovido.

Se o processo terminar durante a substituição, conserva a base e a política e reinicia `fleet daemon watch`. Para um pedido já registado, o Fleet consulta a prova pelo ID original. Uma revisão pendente só admite a publicação do mesmo conteúdo. Se a prova não for conclusiva, a CLI devolve código 5 e mantém a fila parada. Confirma o estado da VM e do observador no fornecedor antes de intervir. Não inicies uma segunda criação. Quando disponível, `fleet replica status --json` indica a etapa em `replacementStage` e se existe um pedido por confirmar em `awaitingEvidence`.

### Limites

O custo de cada atualização inclui o transporte do documento completo e a confirmação em disco. O limite do documento é 16 MiB. A perda do canal ou da reserva impede novas confirmações na origem. Este desenho privilegia a prevenção de duas autoridades ativas. A criação de uma VM requer um adaptador aprovado para o fornecedor. A substituição automática foi exercitada com Firecracker. Cada nova reserva exige autorização própria para criar outra sucessora. Entre a promoção e a confirmação do novo par existe apenas uma cópia operacional.

Só o estado de gestão é replicado. A política, os programas, as credenciais, os diários privados dos adaptadores, as conversas T3 e os ficheiros das máquinas têm de continuar disponíveis por outros meios. Uma reserva pode conhecer uma máquina sem conseguir operar sobre ela. A recuperação da inferência continua a depender dos [diários por execução](inference.md#recuperação-autónoma-por-execução).

## Cópia do gestor

O [auxiliar de cópia](../scripts/backup_state.py) abre `~/.local/state/fleet/live/fleet.sqlite` em leitura e usa a API de cópia online do SQLite. O destino deve ser uma nova pasta absoluta dentro de uma pasta privada do operador, fora do checkout e do estado ativo. A cópia pode conter dados privados. Cifrar antes de qualquer transporte autorizado.

```sh
unset CPA_POOL_KEY
umask 077
parent=$(mktemp -d "$HOME/.fleet-backup.XXXXXXXX") || exit 1
python3 -IB scripts/backup_state.py create "$parent/snapshot" &&
python3 -IB scripts/backup_state.py verify "$parent/snapshot"
```

Exigir dois resultados idênticos com `restored=true`. Conferir o SHA-256 com o registo de origem após a recuperação. Conservar apenas `snapshot/fleet.sqlite` e o recibo em armazenamento privado. Uma falha pode deixar o diretório reservado. Nunca substituir um destino anterior.

O restauro de prova cria uma base isolada, verifica a integridade SQLite e usa o leitor do Fleet para conferir o formato, o documento e o seu resumo. Não inicia serviços, reativa trabalhos ou substitui uma base operacional. Não abrange diários de inferência, autoridade de execução, inventário, políticas, credenciais, contas ou máquinas remotas. Antes de uma recuperação operacional é preciso reconciliar esses estados e os efeitos externos em separado. Os testes cobrem uma escrita por confirmar em WAL, corrupção, acesso inseguro e colisão de destino.
