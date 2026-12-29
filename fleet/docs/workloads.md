# Comandos e conversas com reserva por máquina

[Operação](operations.md) · [Computação](compute.md) · [Conversas T3](thread.md) · [Recuperação da base](checkpoint.md)

Um pedido escolhe uma máquina `ready` do perfil indicado, com leitura dos últimos cinco minutos. Uma conversa e um comando podem correr ao mesmo tempo em máquinas diferentes. Cada máquina aceita um único trabalho Fleet de cada vez. A reserva não deteta processos ou conversas que alguém lance por fora do Fleet. Usa executores dedicados.

O piloto RC28 usou a tarefa fixa `git-roundtrip-v1` com o [adaptador Anthropic](../adapters/anthropic/README.md#primeira-tarefa-de-computação) como executor e com [filas privadas](transport.md) no Mac. Na OpenAI, a [opção de preparação](../adapters/openai/README.md) executa a tarefa dentro do turno da criação.

O [pool cloud](machine-pools.md#pool-cloud) reúne a escolha de um alvo autorizado, a criação opcional de uma geração dedicada, a consulta do recibo e o pedido de fecho. Só as gerações dedicadas recebem esse pedido automático. Para conservar a máquina depois da tarefa, usa o percurso por perfil abaixo. O [percurso Bun](machine-pools.md#executar-um-projeto-bun-aprovado) usa uma geração nova e vincula a criação e o recibo ao conteúdo aprovado. Só o pedido de submissão leva os argumentos internos. A base do gestor guarda o resumo da intenção e o estado, sem o código nem a saída dos testes.

O [provisionamento RC35](cloud-bootstrap.md) regista `git-roundtrip-v1` no gestor isolado da geração. Para consultar o recibo depois de retirar os acessos, usar `fleet provision job status ID` ou `fleet provision job logs ID`. A consulta cruza o estado terminal do gestor com a prova guardada pelo adaptador. O inventário pessoal não recebe esse trabalho. O RC36 confirmou a recuperação de uma tarefa já entregue sem novo envio. Se a entrega estiver registada e o resultado ainda não aparecer, conservar o identificador e os diários. O fecho espera pelo recibo.

Com a [arbitragem opcional](job-authority.md) do RC39, `fleet job status ID` observa o pedido. Se o controlador já terminou, `fleet job reconcile ID` pode cancelar uma reserva ainda não consumida. A partir do consumo só admite consultas ao mesmo recibo. Um estado incerto mantém a reserva da máquina. Na [reserva limitada do RC40](job-authority.md#recuperação-numa-reserva-sem-permissão-de-envio), a reconciliação apenas verifica a decisão existente e o recibo do executor. Uma reserva por consumir continua pendente.

No piloto RC41, uma geração Anthropic com canal privado guarda o resultado de `git-roundtrip-v1` na VM. Para recuperar sem o diário da origem, o laboratório prepara o leitor autenticado antes do envio. Uma marca de execução vazia, um recibo divergente ou a perda da ligação deixam o resultado por confirmar. Não voltar a submeter o trabalho. Este percurso ainda não abrange Bun nem a OpenAI.

O piloto RC42 permite que o executor confirme o recibo à reserva e feche o T3 sem intervenção do Mac. Este transporte exige preparação específica do laboratório. A confirmação de `succeeded` só comprova o resultado da tarefa. A paragem, o fecho do transporte e o arquivo são verificados separadamente.

O RC37 recuperou o trabalho entre gestores com um auxiliar de laboratório. A reserva só consultou o recibo depois de a origem confirmar o corte. A perda da ligação SSH por si só mantém a reserva inativa.

No RC38, o árbitro da Linux Box 1 autorizou uma única passagem da origem para a reserva, limitada à leitura de um recibo já entregue. A falta de resposta do árbitro mantém a tarefa pendente, mesmo após expirar a concessão. A proteção exige que todos os envios passem pelo mesmo controlador. O ensaio não ativa esta política no inventário diário.

## Experimentar sem contas

Em simulação, o primeiro envio devolve `running` com código 3. A primeira consulta de estado conclui o trabalho simulado. O primeiro comando pede uma nova máquina dedicada. O segundo reutiliza a mesma máquina depois de libertada.

```sh
bin/fleet run --simulate --on default --provision auto --name test-a --request-id example-a -- echo teste
bin/fleet job status example-a --simulate
printf '%s' 'Resume os testes' | bin/fleet thread --simulate --on default --name test-a --request-id example-b --stdin
bin/fleet job status example-b --simulate
bin/fleet job logs example-b --simulate
bin/fleet status --simulate
```

Para testar o processo local real e uma conversa T3 sintética, usa `python3 -B scripts/smoke_workloads.py`. A prova usa um HOME privado temporário, lê os identificadores da máquina e do arranque para os comparar, corre um comando de teste e confirma que os dois modos se excluem. A integração da máquina é sintética.

## Acompanhar o pedido num comando

```sh
fleet run --simulate --on default --provision auto --wait 60 --request-id demo-c -- echo teste
fleet thread --simulate --on default --wait 60 --request-id demo-d -- "Resume o teste"
```

`--wait` aceita entre 1 e 86 400 segundos. O cliente acompanha a criação em fila e depois o trabalho que recebeu confirmação de arranque. Só o processo do cliente conserva os argumentos. Se terminar antes da criação, a fila pode preparar a máquina mas não possui o comando. Quando a operação termina, o cliente volta a ler a política antes de enviar o trabalho. A identidade nova exige uma autorização própria. Consultar o [guia de provisionamento](provision.md).

O prazo limita novas consultas. Não interrompe uma chamada em curso nem cancela a tarefa. Ao expirar devolve a última resposta, que pode continuar em fila ou em execução. Uma resposta incerta interrompe a espera de imediato. Usa o mesmo ID para consultar o estado.

## Escolha do destino

- Sem `--provision`, o Fleet procura capacidade já aprovada por ordem de nome. `--name` restringe a escolha. A falta de capacidade ou de um destino elegível devolve `busy` sem abrir uma sessão.
- `--provision auto` ou `--provision anthropic` pede explicitamente uma máquina nova. A criação e o trabalho usam o mesmo pedido lógico. A criação fica registada como operação separada com ID derivado do pedido. Só o perfil com servidor obrigatório é admitido nesta via real. O Codex Cloud continua limitado ao turno verificado.
- Uma criação em fila, bloqueada ou incerta devolve a operação. Acompanha-a com `fleet operation get ID`. A criação não concede acesso automaticamente. Fixa a nova identidade e as autorizações no operador e no destino antes do primeiro trabalho. Se a operação ficou pendente, depois de concluída volta a apresentar o comando original com os mesmos argumentos e ID. Nenhum prompt fica na fila do gestor.
- A conclusão do trabalho liberta a vaga. A VM fica disponível até à retirada explícita. Os comandos de ciclo de vida aguardam pelos trabalhos ativos. Uma retirada cloud continua a exigir confirmação da libertação pelo fornecedor.

## Política privada

Exemplo parcial de `workloads` dentro da política do coordenador. Substitui os valores fictícios e usa o resumo de cada executável obtido por `fleet adapter digest`. O perfil tem de continuar aprovado em `profiles`. Uma máquina com malha exige também a entrada `trusted` da geração e do ambiente atuais.

```json
{
  "workloads": {
    "compute": {"path": "/opt/fleet/adapters/compute/fleet-compute", "supports": ["receipt-v1"], "sha256": "DIGEST", "mode": "automatic", "limit": 2},
    "thread": {"path": "/opt/fleet/adapters/thread/fleet-thread", "sha256": "DIGEST", "mode": "automatic", "limit": 2},
    "targets": {
      "test-a": {"generation": 1, "externalId": "EXTERNAL", "environmentId": "ENVIRONMENT", "bootId": "BOOT", "modes": ["compute", "thread"]}
    }
  }
}
```

A política de [computação](compute.md) controla o destino SSH, a pasta, os limites e a lista de comandos. A política de [conversas](thread.md) controla o projeto, o fornecedor, o modelo e o prazo. O acesso T3 entre pares, as credenciais do modelo e o transporte privado são independentes destas permissões. Nenhum comando cria credenciais ou abre a rede.

## Projetos aprovados

A candidata RC88 permite escolher automaticamente uma geração já autorizada da reserva com `cloudPool.useWarmProjects`. Seguir as [regras de admissão](warm.md#admissão-de-trabalho) e manter a autorização do executor por geração. O ensaio usou um executor local.

Um pedido `project-v1` leva uma revisão Git aprovada ao executor de [computação](compute.md), corre um comando autorizado numa pasta nova e devolve alterações, artefactos e saída confirmados. O ensaio RC56 compila e testa um projeto Go. O adaptador Anthropic não aceita esta tarefa. Usa o adaptador `fleet-compute` num alvo local ou SSH.

### Aprovar

1. Fixa a revisão com o ID completo do commit. O resumo cobre a revisão, a árvore Git, os caminhos, os modos e o conteúdo.

   ```sh
   git -C /caminho/projeto rev-parse HEAD
   adapters/compute/fleet-compute project-digest /caminho/projeto REVISÃO
   ```

2. Revê o código e acrescenta o projeto ao alvo em `~/.config/fleet/compute.json`, com `slots: 2` para dois trabalhos ao mesmo tempo.

   ```json
   "projects": {
     "medidas": {
       "source": "/caminho/projeto",
       "revision": "<commit>",
       "sha256": "<resumo>",
       "toolPath": ["/usr/local/go/bin"],
       "commands": [
         {"argv": ["go", "build", "-buildvcs=false", "-o", "dist/app", "."], "artifacts": ["dist/"]},
         {"argv": ["go", "test", "./..."]},
         {"argv": ["go", "generate", "./..."], "changes": ["generated/"]}
       ]
     }
   }
   ```

3. Submete o argv exato. Não há coincidência parcial nem argumentos adicionais.

   ```sh
   fleet run --on default --request-id medidas-001 -- project-v1 medidas sha256:RESUMO go test ./...
   ```

`source` é o repositório no controlador, de onde só são lidos objetos Git. Alterações locais por gravar num commit não seguem. `toolPath` acrescenta pastas do destino ao `PATH`. `artifacts` e `changes` aceitam ficheiros exatos ou pastas terminadas em `/`.

### O que acontece no destino

- **Pasta e ambiente.** Cada pedido recebe uma pasta 0700 com `src`, `home` e `tmp`. `HOME` e `TMPDIR` apontam para aí. O trabalho recebe também `FLEET_PROJECT_NAME`, `FLEET_PROJECT_REVISION`, `FLEET_PROJECT_SHA256` e `FLEET_PROJECT_RUN`. Nenhuma variável ou credencial do controlador passa. A pasta não tem `.git`.
- **Resultado.** Os ficheiros da revisão que mudaram ou desapareceram são sempre incluídos. Um ficheiro novo só entra se estiver em `changes` ou `artifacts`. Os restantes ficam contados em `omitted`, com até 200 nomes no manifesto. Um artefacto declarado em falta transforma um sucesso em `failed/artifact_missing`. Ligações simbólicas nos caminhos declarados, nomes de credenciais, chaves privadas e excesso de tamanho recusam o resultado inteiro.
- **Limpeza.** Antes de libertar a vaga, o supervisor termina os processos que saíram do grupo mas mantêm a marca do trabalho, sela o resultado e apaga a pasta. Um trabalho incerto conserva a pasta até `fleet-compute resolve`.

### Recolher

Depois de o trabalho terminar, usa o ID original. Confirma `data.result.status`, a revisão, o resumo da origem, as contagens e o caminho local. Pede a limpeza apenas quando tiveres o resultado esperado.

```sh
fleet job collect medidas-001 --json
fleet job discard medidas-001 --json
```

O mesmo ID permite repetir a recolha e confirmar a limpeza depois de uma resposta perdida. Um trabalho com código de saída 4 pode ter um resultado útil. Se faltar uma prova, preserva a geração e consulta o recibo.

`collect` confirma o recibo, a política atual, cada resumo e a árvore Git. O controlador reconstrói essa árvore num repositório temporário a partir da revisão aprovada. Só depois grava `manifest.json`, `changes.patch`, `log.txt`, `result.json` e `artifacts/`. A origem não é alterada. Para integrar, revê o patch e usa `git apply --index --binary changes.patch` sobre a mesma revisão. `log.txt` tem o fim da saída, até `logReplyBytes`. Não filtra segredos escritos pelo comando.

`discard` apaga a cópia do destino depois de voltar a confirmar a cópia local. Recolhe antes de mudar o resumo na política ou de fechar a máquina. Com o resumo mudado, `collect` devolve `project_digest_mismatch`.

### Contrato para o gestor

| Elemento | Valor |
| --- | --- |
| Capacidades | `project-v1` e `receipt-v1` em `workloads.compute.supports`. O gestor exige ambas antes de enviar `argv[0] == "project-v1"`. O perfil declara à parte as ferramentas, por exemplo `tool:go` |
| Submissão | `["project-v1", NOME, "sha256:<64 hex>", PROGRAMA, ARGUMENTOS...]` em `argv`. `submit`, `status` e `logs` mantêm os campos. O resumo e o comando ficam abrangidos por `intent` |
| `collect`, `discard` | O mesmo pedido de `status`, com `receiptId`. Sem `argv`. Aplicam-se a trabalhos terminados |
| Campo novo na resposta | `result`, só nestas ações. O gestor valida o conteúdo sem guardar o caminho nem os artefactos |
| `result.status` | `pending`, `collected`, `unavailable` com `reason`, ou `discarded` com `sha256` |
| Com `collected` | `path`, `sha256` do manifesto, `patchSha256`, `sourceSha256`, `revision`, `baseTree`, `tree` e as contagens `changes`, `artifacts`, `missing` e `omitted` |
| Falha | `status`, `reason` e `exitCode` descrevem o trabalho. Um `failed` pode ter `exitCode` 0 quando o resultado foi recusado. Um `blocked` ou `uncertain` nestas ações não altera o estado já registado do trabalho |
| Prazo | O adaptador limita a chamada em bloco a 75 s, dentro dos 90 s do gestor |

O gestor confirma a identidade da máquina, a autorização atual e o recibo. A retirada de uma máquina com resultados por tratar fica bloqueada em `project_result_pending`. Depois de `discard`, o gestor guarda o resumo confirmado do manifesto. A primeira tarefa de projeto exige uma base de versão 11 ou 12 com réplica. Atualiza todos os escritores antes de a usar.

A CLI admite um trabalho por máquina. Para dois trabalhos simultâneos, usa duas máquinas. A execução genérica de `project-v1` exige o adaptador de computação sem autoridade de recibos externa. O pool de criação automática da Anthropic ainda só aceita as tarefas fixas documentadas.

O digest do adaptador cobre os mesmos três ficheiros. Atualiza-o na política depois de instalar esta versão e com os trabalhos anteriores terminados.

### Limites

- A separação é por pasta, ambiente e grupo de processos do mesmo utilizador. Não é uma sandbox. Um projeto malicioso pode ler ficheiros da conta, usar a rede ou apagar a sua própria marca. Usa executores dedicados e código revisto.
- Não há quota de disco, memória ou CPU durante a execução. Os limites aplicam-se à origem, ao tempo, aos logs e ao resultado.
- São recusados submódulos, ligações simbólicas, nomes que não sejam UTF-8, nomes de credenciais e chaves privadas na origem. O Git LFS chega como ponteiro.
- As dependências têm de estar na revisão ou acessíveis ao comando. O adaptador não instala ferramentas nem dá acesso a registos privados. Um comando que precise de `.git` falha.

## Interrupções

O coordenador persiste primeiro a reserva e o resumo da intenção. Guarda a identidade, o adaptador e o recibo. Os argumentos, o prompt e os logs ficam fora da base de gestão e dos seus checkpoints. No destino, os comandos e os resultados podem ficar guardados. Evita segredos nos argumentos. Para prompts usa `--stdin`. O limite da CLI é 64 KiB.

| Estado | Código | Ação |
| --- | --- | --- |
| `running` | 3 | A vaga continua ocupada. Consultar `fleet job status ID`. |
| `uncertain` | 5 | A vaga continua ocupada. Reconciliar a identidade e os efeitos no destino. |
| `blocked` | 3 | O adaptador confirmou que não enviou. |
| `failed` | 4 | Consultar o motivo e o código de saída quando disponível. |
| `succeeded` | 0 | Consultar `fleet job logs ID`. |

Repetir um envio registado com o mesmo ID consulta o estado. Alterar o conteúdo com o mesmo ID dá conflito. Os logs são consultados no adaptador e não libertam a vaga. O gestor consulta os trabalhos ativos após um minuto sem atualização. Se o processo cair entre a reserva e o envio pode não haver recibo no destino. A vaga fica bloqueada até haver prova do desfecho. Uma mudança de arranque ou de adaptador não transfere o trabalho para outra identidade.

Com `workloads.compute.supports` a incluir `receipt-v1`, cada novo comando recebe um identificador de recibo próprio, associado à intenção, ao destino, ao arranque e ao adaptador. O gestor grava-o antes do envio e espera pela réplica quando configurada. Na primeira passagem após a eleição, a reserva consulta o executor para os trabalhos ativos da liderança anterior, sem depender da hora do coordenador perdido. Um recibo incompatível conserva a vaga. O mecanismo assume que o executor e o seu diário são de confiança. Não é uma garantia sobre qualquer efeito que um programa cause noutro serviço.

O primeiro trabalho muda o formato da base para a versão 3, ou 4 com réplica. O primeiro recibo vinculado requer as versões 5 ou 6, respetivamente. Atualiza os dois lados antes de usar esta função. Um executável anterior recusa essa base. Reverter o executável não converte o estado antigo.
