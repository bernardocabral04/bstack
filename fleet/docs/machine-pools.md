# Machine pools

Um pool agrupa máquinas do inventário próprio do Fleet. Uma máquina pode pertencer a vários pools e mantém as mesmas vagas em todos. O pool de máquinas é independente das contas de inferência e dos perfis de provisionamento.

## Configuração

Usa um [inventário nativo](inventory.md) ativo. Guarda a [definição de exemplo](../examples/machine-pools.json) em `~/.local/state/fleet/inventory/machine-pools.json`, com modo 0600, no diretório privado do inventário. Adapta os nomes e as permissões a cada instalação. Distribui a mesma definição pelos participantes. A CLI lê o ficheiro a cada chamada. Para desativar a política basta mover esse ficheiro para fora da pasta. As versões anteriores ignoram-no.

- Em `pools`, dá a cada grupo um identificador em minúsculas, uma lista ordenada de máquinas distintas e uma estratégia. Podes criar mais grupos no mesmo ficheiro.
- Em `routes`, define uma lista ordenada de pools por tarefa. O primeiro grupo com capacidade ganha. O Fleet só consulta o seguinte quando precisa dele. Uma lista sem destino elegível devolve `wait`. A configuração rejeita referências desconhecidas, duplicados, grupos sem estratégia e rotas automáticas para `cloud`.
- Em `runFrom`, indica para cada destino as origens de execução remota previstas. É um filtro adicional para a CLI. A autenticação e os limites de acesso pertencem ao SSH. Nunca autorizes `pool-exec` numa chave de consulta. O identificador de origem declarado no pedido não prova a identidade do cliente.
- Sem ficheiro ou sem regra para a tarefa, mantém-se a escolha anterior. `normal` fica local por defeito. `desktop` e `ios` exigem a máquina do papel desktop. Uma política de pools explícita limita também as rotas urgentes. O Fleet não sai dos grupos configurados.

## Escolha e execução

Quando o destino é obrigatório, usa `fleet run --machine linux-box-1 --home --dry-run -- /usr/bin/hostname`. Confirma o campo `target` antes de retirar `--dry-run`. Basta a máquina constar do inventário e cumprir as regras de acesso e capacidade. Pode estar fora de todos os pools. Se estiver bloqueada, o plano fica sem destino e a execução termina com código 3. O Fleet nunca tenta outra máquina.

Para escolha automática, usa `--pool`. A opção `--prefer` dá preferência a um membro. Ambas são incompatíveis com `--machine`.

```sh
fleet pool list
fleet pool status linux-boxes --json
fleet route build
fleet route tests --pool linux-boxes --prefer linux-box-2 --json
fleet run --pool linux-boxes --home --dry-run -- /usr/bin/true
fleet run --pool linux-boxes --home -- /usr/bin/hostname
fleet run --pool linux-boxes -- bun test
```

Uma consulta verifica identidade, idade dos dados, memória, CPU, disco e vagas. O destino pesado precisa também de `heavy`. `route` recomenda uma máquina, inclusive para delegações T3. `canRun` indica se a política admite uma tentativa de execução direta a partir desta origem. `run --pool` elimina os destinos que só permitem consulta e volta a medir os recursos no destino. A simulação mostra a seleção sem reservar vaga, verificar o checkout remoto ou arrancar comandos.

| Estratégia | Escolha |
| --- | --- |
| `capacity` | 45% de vagas livres, 30% de folga de CPU e 25% de memória utilizável livre. Bónus de 0,10 para a origem ou a máquina indicada em `--prefer` |
| `least-loaded` | Mesma pontuação sem o bónus |
| `weighted` | Multiplica a pontuação sem bónus pelo peso de cada membro em `weights`. O valor por omissão é 1 |
| `affinity` | Prefere a máquina indicada ou a origem, se elegível |
| `priority` | Primeiro membro elegível |
| `round-robin` | Roda por tentativa de despacho na origem, sob bloqueio. Consultas e simulações não avançam o cursor |

A ordem de declaração desempata. A afinidade é uma preferência de máquina. O Fleet não pesquisa repositórios na rede. Para comandos de projeto remotos exige um checkout limpo, na mesma pasta relativa à pasta pessoal, com a mesma origem Git e revisão. Não copia o projeto, dependências, variáveis locais nem segredos. Usa `--home` apenas para comandos independentes de projeto. O transporte remoto reserva a entrada padrão para o pedido e preserva os argumentos sem os interpolar na shell.

A reserva da vaga acontece no executor de destino, com o mesmo bloqueio de `fleet run` ou através de `heavy`. Uma corrida pode provocar recusa. O Fleet nunca repete um comando após despacho. Se o SSH devolver 255, verifica o destino antes de repetir. `fleet run -- COMANDO` continua local. `run --on` conserva o percurso de perfis geridos.

Mantém VMs e anfitriões que partilhem recursos fora da distribuição automática conjunta até existir contabilização da capacidade física partilhada.

## Pool cloud

O nome `cloud` com `members: []` reserva o despacho explícito para o gestor de ambientes. O comando `pool status cloud` continua a mostrar apenas membros do inventário. Um grupo com membros usa o executor normal. Não há transição automática de uma rota local para uma conta cloud.

Com o inventário próprio ativo, experimenta o ciclo isolado, sem conta nem envio de código.

```sh
fleet run --pool cloud --simulate --dry-run --request-id demo -- bun test
fleet run --pool cloud --simulate --wait 60 --request-id demo -- bun test
fleet job status demo --simulate
```

Para utilização real acrescenta à política privada uma secção como a seguinte. A localização do ficheiro é ilustrativa. São também necessários o digest aprovado do perfil, o orçamento e os [adaptadores de provisionamento](provision.md) e de [computação](workloads.md) fixados por digest.

```json
{
  "cloudPool": {
    "profile": "pilot",
    "file": "/caminho/privado/pilot.yaml",
    "commands": [["git-roundtrip-v1"]],
    "provision": "anthropic"
  }
}
```

Cada comando autorizado tem de coincidir argumento a argumento. Para reutilizar máquinas, indica uma lista ordenada em `targets`. Cada uma precisa da sua autorização em `workloads.targets`, do perfil aprovado, de uma leitura recente e de capacidade livre. O Fleet preserva estes alvos após a tarefa. Omite `provision` para proibir a criação de máquinas. Os alvos reutilizáveis têm de ser ambientes Anthropic. Com `"provision": "openai"` o trabalho decorre [dentro de um turno](#trabalho-por-turno-na-openai).

Se nenhum alvo for elegível, o exemplo permite criar uma geração dedicada ao pedido. O fornecedor e o executor `compute` devem apontar para o mesmo adaptador automático Anthropic com suporte a `receipt-v1`. A configuração acima autoriza a tarefa fixa `git-roundtrip-v1`, que também tem de estar aprovada no adaptador.

```sh
fleet run --pool cloud --request-id piloto-001 --dry-run -- git-roundtrip-v1
fleet run --pool cloud --request-id piloto-001 --wait 300 --json -- git-roundtrip-v1
```

Guarda o ID antes do primeiro envio. Em automação é obrigatório. O prazo limita novas consultas. Se o cliente parar antes da submissão, retoma com o mesmo ID e os mesmos argumentos. Se já houve envio, a CLI consulta o recibo. Uma resposta incerta não autoriza repetir a tarefa ou apagar a máquina.

Após o estado terminal, o cliente ou o gestor pede o fecho da geração dedicada uma vez. Uma tarefa com `data.job.status=succeeded` pode devolver `cleanup_pending` e código 3 quando só o arquivo está confirmado. Consulta a operação indicada em `nextAction` antes de considerar a capacidade ou o orçamento livres.

### Se o cliente desaparecer durante a criação

Com `cloudPool.resumeProvisioned: true`, o gestor pode iniciar o trabalho numa máquina dedicada da Anthropic depois de a criação terminar, mesmo que o cliente já tenha saído. Ativa esta opção apenas se quiseres que a autorização sobreviva à saída do cliente. Por omissão fica desligada. Abrange `git-roundtrip-v1` e `bun test` com o resumo do projeto fixado. Só se aplica a pedidos novos.

O gestor confirma a política, o adaptador, a autoridade, a geração, a identidade do arranque e a disponibilidade antes de reservar o trabalho. Uma autorização retirada durante as verificações de leitura anula a reserva local. Se a criação já puder ter saído, o gestor preserva o pedido para reconciliação. Com `dispatch_withdrawn` ou `observation_expired`, inspeciona a geração original e confirma a autorização ou a observação. Não cries outro ID. Se já existir um registo de submissão, mesmo incerto, o gestor só consulta o recibo.

### Reserva de servidores

Na candidata RC88, [a seleção de projetos](warm.md#admissão-de-trabalho) usa `cloudPool.useWarmProjects` com um comando fixado por revisão e uma autorização de execução por geração. Não ativar esta opção na instalação RC87.1.

O [controlador da reserva](warm.md#admissão-de-trabalho) prepara máquinas Anthropic até ao objetivo aprovado. Com `cloudPool.useWarm`, o pedido Git pode reutilizar uma dessas máquinas antes de criar outra. A opção `verifyOnDemand` autoriza uma verificação de disponibilidade quando chega trabalho. Consulta `fleet warm status --json` para distinguir disponibilidade recente, prova expirada e libertação pendente.

### Trabalho por turno na OpenAI

Com o [cliente oficial](openai-cli.md), `fleet job cancel-turn ID --json` pede a interrupção do turno de criação associado ao ID do trabalho. A política tem de declarar `turn-cancel` em `providers.openai.supports`. A operação exige o cliente original na mesma máquina. A CLI pode interrompê-lo enquanto o gestor eleito espera pela resposta. Uma réplica passiva não pode cancelar. `turn_ended` preserva o resultado anterior. `cancel_unavailable` ou `cancel_unconfirmed` deixam o trabalho por esclarecer. Confirma o resultado na operação original. Interromper não prova arquivo nem libertação.

Um `bootstrap` interrompido pode consultar o diário do cliente oficial. Com `recoverTurn` o adaptador pode consumir um turno adicional para pedir o resultado na mesma tarefa. Só `not_created` confirmado pelo diário permite fechar a criação como não enviada. Um diário ausente conserva a incerteza. As referências `account:<ref>` e `project:<ref>` em `supports` são verificadas após o turno.

Uma tarefa Codex termina com o turno e não deixa um servidor nem um executor. Por isso o pool envia um único pedido. O [adaptador OpenAI](../adapters/openai/README.md#tarefa-inicial-firsttask) prepara o T3, executa `git-roundtrip-v1` e devolve o recibo no mesmo turno. O gestor confirma a prova e pede o arquivo. É o percurso do RC33, com o mesmo comando dos restantes pools.

```json
{
  "providers": {
    "openai": {"path": "/caminho/fleet-openai", "sha256": "<sha256>", "mode": "automatic", "limit": 1,
               "costCents": 0, "supports": ["tool:git", "t3", "git-roundtrip-v1"]}
  },
  "cloudPool": {
    "profile": "openai-task",
    "file": "/caminho/privado/pilot.yaml",
    "commands": [["git-roundtrip-v1"]],
    "provision": "openai"
  }
}
```

Junta estas secções à política privada, com o digest do perfil em `profiles` e o orçamento. `workloads` não é necessário. No destino predefinido de `openai.json` define `firstTask` como `git-roundtrip-v1`. A capacidade `git-roundtrip-v1` em `supports` declara que já verificaste essa configuração.

- Com o [cliente oficial](openai-cli.md), fixa o executável `fleet-openai-cli`, o ambiente e o espaço de trabalho. Omite `archiveTask`. O pedido termina em `cleanup_pending` mesmo com trabalho bem-sucedido, até haver confirmação de libertação.
- No percurso Chrome, define `archiveTask` como `true` e seleciona em **Location** o ambiente do destino antes de executar. A CLI não muda a seleção, ao contrário do controlador RC33.

```sh
fleet run --pool cloud --request-id turno-001 --dry-run --json -- git-roundtrip-v1
fleet run --pool cloud --request-id turno-001 --wait 600 --json -- git-roundtrip-v1
```

- **Antes de gastar o turno.** O plano recusa perfis que exijam servidor, pares, recuperação automática ou integrações, com `server_turn_scoped` ou `integration_turn_scoped`. Também indica `git_required`, `not_automatic`, `unsupported:git-roundtrip-v1` e os bloqueios habituais de perfil, adaptador e orçamento. O aviso `task_turn_scoped` lembra que nada fica disponível depois. A política recusa `targets`, `bunProjectSha256` e qualquer outro comando.
- **Durante o turno.** Com `turn_running` ou `result_not_visible`, a CLI volta a ler a tarefa original até ao prazo de `--wait`. Se o prazo terminar, repete o comando com o mesmo ID. O gestor também segue um turno pendente por ciclo, com intervalos entre um minuto e uma hora. No ciclo seguinte regista o resultado e pede o fecho, incluindo em caso de falha com tarefa identificada. A consulta não repete o envio. Se autorizaste `recoverTurn`, pode consumir o turno adicional previsto.
- **Prova.** `data.job.status` só passa a `succeeded` quando a máquina está em `task_verified` e o diário privado do adaptador contém o recibo do pedido exato. O gestor recalcula o objeto Git a partir do desafio, do nome e da geração. Compara também a tarefa externa, o ambiente e o arranque. `data.job.reason` é `task_verified` e `receiptId` resume a prova. Não há `exitCode`, porque o recibo do turno não o inclui. A máquina nunca passa a `ready` nem recebe outro trabalho.
- **Falha definitiva.** Um recibo ausente ou diferente dá `failed`, com motivos como `first_task_missing`, `first_task_mismatch` ou `preparation_missing`. O estado `failed` significa que não há prova de sucesso. O gestor pede o arquivo da tarefa criada. O adaptador pode recusar com `archive_not_ready` se a página não tiver um resultado legível.
- **Resposta incerta.** `identity_mismatch` e `first_task_unproven` devolvem `uncertain` com código 5, sem registar o trabalho nem arquivar. Corrige o acesso ao diário e repete o mesmo ID. Se a criação ficou incerta, usa `operation resume` com o ID em `nextAction` e depois repete o comando. O adaptador consulta o diário sem reenviar.
- **Fecho.** O arquivo confirmado fica em `cleanup_pending`, com código 3 mesmo após sucesso. A vaga e o orçamento continuam reservados até confirmares a libertação com `operation confirm-release`.

Limites deste percurso:

- A escolha entre fornecedores continua explícita. `provision` não aceita `auto`.
- Se o cliente morrer depois da verificação e antes de registar o resultado, o gestor ativo consulta o diário original no ciclo seguinte. Exige a mesma geração, o estado `task_verified` e uma política ainda válida. Com prova conclusiva, grava o resultado e pede o fecho uma única vez. Esta recuperação foi integrada depois da RC54.4. Sem gestor, repete o comando com o mesmo ID.
- A prova depende do diário na máquina que criou a tarefa. Um gestor de reserva noutro computador devolve `first_task_unproven`.
- Um `bootstrap` ou `verify` com resposta perdida fica `uncertain` e exige reconciliação manual. Um bloqueio definitivo como `tool_missing` conserva a tarefa. Fecha-a com `fleet destroy NOME --generation N` depois de confirmares o estado.
- O [ensaio com a CLI](../cmd/fleet/cloud_pool_turn_test.go) usa os módulos reais do adaptador e uma página simulada. Este percurso ainda não correu numa conta OpenAI. O recibo é uma declaração da VM e não uma atestação do fornecedor.

### Executar um projeto Bun aprovado

Para uma geração nova usa o perfil `bun-pilot` de [pilot.yaml](../examples/pilot.yaml) e aprova o seu digest. O fornecedor tem de declarar `tool:bun`, `tool:git` e `t3`. O executor precisa de `receipt-v1`. Usa a ferramenta [rc34_bun.py](../scripts/rc34_bun.py) para obter o SHA-256 do conteúdo de um projeto autónomo revisto pelo operador. A pasta tem de estar acessível ao adaptador no computador que faz a submissão.

```sh
python3 -B scripts/rc34_bun.py "$PWD/tests/cloud/rc34/bun/project"
```

Na política privada, substitui a secção do exemplo anterior pela seguinte, com o caminho e os 64 algarismos hexadecimais do projeto aprovado.

```json
{
  "cloudPool": {
    "profile": "bun-pilot",
    "file": "/caminho/privado/pilot.yaml",
    "commands": [["bun", "test"]],
    "provision": "anthropic",
    "bunProjectSha256": "<sha256>"
  }
}
```

No alvo `default` do adaptador Anthropic com a imagem fixada, define `firstTask` como `bun-test-v1` e `bunProject` como `{"path":"/caminho/absoluto/projeto","sha256":"<sha256>"}`. As duas configurações devem coincidir. Confirma o valor em `data.bunProjectSha256` no plano antes de executar.

```sh
fleet run --pool cloud --request-id bun-001 --dry-run --json -- bun test
fleet run --pool cloud --request-id bun-001 --wait 300 --json -- bun test
```

O plano é local. A verificação prévia do adaptador lê o projeto antes de abrir o Chrome. Na submissão volta a ler os ficheiros e exige também o resumo indicado pelo gestor. O conteúdo aprovado segue pela sessão da Anthropic. Revê o código e a sua adequação à cloud antes de o autorizar. Os filtros de ficheiros e o ambiente de execução reduzido não garantem isolamento de código malicioso.

Com o resumo configurado, este comando reserva uma geração dedicada, mesmo que existam alvos livres. Uma alteração do resumo exige um novo ID. Perante uma resposta incerta consulta o recibo original antes de decidir se há outro trabalho a fazer. O ID e a revisão evitam duplicações na retoma. Sem o resumo, `bun test` real continua limitado a alvos existentes e explicitamente autorizados. Argumentos adicionais não fazem parte da tarefa fixa.

Um teste falhado conserva o estado `failed` e o código 4 se o arquivo estiver pendente. Consulta `data.job.exitCode`, `data.cleanup` e `nextAction` separadamente. Uma resposta incerta do fornecedor durante o fecho tem código 5.
