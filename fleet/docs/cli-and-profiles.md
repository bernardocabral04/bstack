# CLI e perfis

[Início](../README.md) · [Exemplo de fleet.yaml](../examples/fleet.yaml)

As [consultas](queries.md) usam o [inventário próprio](inventory.md) quando está ativo e mantêm compatibilidade com o inventário legado. A gestão usa estado próprio. O [guia de operação](operations.md) distingue a implementação atual dos objetivos de produção.

## Pedidos em espera na candidata RC108

O percurso de projeto exige `useWarmProjects`, uma revisão fixada, um comando aprovado e pelo menos uma geração da reserva já autorizada. Planear com `fleet run --pool cloud --enqueue --request-id ID --dry-run --json -- project-v1 NOME sha256:RESUMO COMANDO`. Confirmar o plano e retirar apenas `--dry-run` para entrar na fila. Durante a espera a base requer leitores e gestores compatíveis com o esquema 16. Após o sucesso, confirmar os artefactos com `fleet job collect ID` antes de `fleet job discard ID`. A fila não cria novas autorizações.

Com CLI e gestor compatíveis com o esquema 15 e a reserva Anthropic autorizada, `fleet run --pool cloud --enqueue --request-id teste-107 -- git-roundtrip-v1` regista o pedido. O estado `queued` e o código 3 indicam que ainda aguarda uma vaga. Consultar com `fleet job status teste-107`. Antes da atribuição, `fleet job cancel-queued teste-107` retira o pedido. Sair ou atingir o prazo de `--wait` não o cancela. Sem `--enqueue` mantém-se a resposta habitual quando não há capacidade. A RC87.1 instalada não inclui esta opção.

## Ciclo completo da Anthropic

A [CLI instalada](cloud-bootstrap.md) aceita `fleet provision preflight` e `fleet provision run RUN`. Este percurso cria uma geração privada do perfil `wired`, verifica o T3 e as integrações, executa a tarefa Git aprovada e fecha a sessão. O comando de consulta lê o estado dessa geração. Os outros comandos de gestão continuam a usar o inventário e a política habituais.

## Experiência pretendida

Quem pede uma máquina escolhe o fornecedor e, quando necessário, o perfil. O fornecedor determina **como obter o ambiente**. O perfil determina **o que deve funcionar no fim**. A política local determina **quem pode fazê-lo, com que orçamento e com que acessos**. As versões aprovadas ficam registadas para repetir o mesmo plano numa recuperação.

```sh
fleet create anthropic
fleet create openai --profile development --dry-run
fleet create auto --profile frontend --request-id build-184
fleet add ssh bernardo@servidor --name worker-03 --profile backend
fleet apply worker-03 --profile development --dry-run
fleet inspect worker-03 --managed --json
```

Uma execução interativa gera e mostra o ID antes de submeter. A automação fornece `--request-id` estável para qualquer mutação. `fleet operation get <id>` consulta o progresso. `fleet operation resume <id>` volta a verificar a condição pendente. Um efeito incerto exige reconciliação prévia. Uma repetição intencional tem outro ID.

| Grupo | Interface | Comportamento |
| --- | --- | --- |
| Consulta | `list`, `inspect <nome>`, `route <tipo>` | Primeira entrega. Inventário, detalhe e recomendação com razões. `wait` não cria uma reserva. |
| Diagnóstico | `status`, `health <nome>`, `doctor` | Distinguir última observação, verificação ativa e problemas de integração. |
| Preparação | `providers`, `profile show <perfil>`, `create <fornecedor>`, `add local`, `add ssh <destino>`, `apply <nome>` | Capacidades, perfil resolvido, máquina nova, integração de uma existente e correção de desvios. |
| Execução | `run -- <comando>`, `sync`, `collect`, `finish`, `gc` | Execução local sob admissão e transferência de alterações com pré-visualização. A delegação continua no T3. |
| [Pools](machine-pools.md) | `pool list`, `pool status <nome>`, `run --pool <nome> -- <comando>` | Escolher um membro com capacidade. O pool vazio `cloud` permite pedir uma geração dedicada através de uma política privada. |
| Ligações | `mesh status`, `mesh ready --expect 4`, `mesh reconcile`, `mesh verify` | Mostrar diferenças, [verificar a prontidão](mesh.md#saber-se-a-malha-está-pronta), aplicar vínculos aprovados e verificar cada direção com testes identificáveis. |
| Ciclo de vida | `wake`, `recover`, `drain`, `remove`, `destroy` | Reativar uma sessão, reparar, bloquear novas tarefas, desligar uma máquina própria ou terminar um recurso cloud gerido. Exigir nome e geração para destruir. |
| Serviço | `daemon start`, `daemon status` | Executar o coordenador e diagnosticar a sua disponibilidade. |

`--dry-run` mostra dependências, efeitos em ambos os lados, acessos pedidos, custos ou incógnitas e obstáculos. Não cria reservas, sessões, logins, vínculos ou cobranças. `auto` filtra por requisitos e política, depois escolhe o menor custo declarado. Mostrar os candidatos excluídos. Não mudar de fornecedor após um envio incerto.

## Diagnóstico antes de criar

```sh
fleet doctor cloud
fleet doctor cloud --file examples/pilot.yaml --profile openai-task --json
```

O comando usa as regras de seleção de `create auto` sobre uma leitura do estado local. Para cada fornecedor mostra o âmbito da oferta (`session` ou `turn`), o modo aprovado, o custo previsto, os lugares ocupados, os bloqueios e os avisos do perfil. `reservedCents` inclui as gerações à espera de prova de libertação. O orçamento é o da política, não uma consulta à faturação.

- Código 0 e `planned` indicam o candidato mais barato elegível. Um empate favorece a Anthropic. A execução volta a verificar a admissão.
- Código 3 e `no_eligible_provider` indicam que ambos foram excluídos. Consultar `data.providers[].obstacles`. Com um gestor remoto ou réplica configurada, o diagnóstico local recusa decidir com base numa cópia potencialmente desatualizada.
- `uncertainOperations` e `cleanupPending` contam operações por fornecedor. Consultar `fleet status` e depois `fleet operation get ID` antes de intervir numa operação anterior. Não reenviar uma intenção incerta com outro identificador.

Esta leitura não executa adaptadores, abre browsers, inicia sessões ou reserva recursos. A elegibilidade local não comprova autenticação, capacidade remota ou o funcionamento de um servidor. O comando `doctor` sem argumentos mantém o formato anterior.

Para exigir os clientes oficiais, fixa na política o executável [fleet-anthropic-cli](../adapters/anthropic/fleet-anthropic-cli) ou [fleet-openai-cli](../adapters/openai/fleet-openai-cli) e o respetivo resumo de `fleet adapter digest CAMINHO_ABSOLUTO`. Ambas as entradas usam Python 3.11 ou posterior, incluem os módulos Python no cálculo do resumo e recusam configurações com destinos web. Os guias [Anthropic](anthropic-cli.md) e [OpenAI](openai-cli.md) descrevem os requisitos de conta, ambiente e recolha.

## Perfil declarativo

Tal como uma receita de construção, o ficheiro descreve o ambiente repetível. Também serve para corrigir uma máquina já criada, conservando projetos, conversas e alterações locais. O exemplo está embutido no binário, sem comandos arbitrários ou credenciais.

- `base` define Git, Agent Home, rede, T3 e recuperação. `default` acrescenta Node, Bun, Claude e a referência ao CPA Work. Omitir `--profile` escolhe `defaultProfile`.
- `development` exige também Codex. `frontend` exige Chromium e `backend` exige Docker. `mobile` exemplifica um perfil para iOS em macOS. `research` deriva diretamente de `base`.
- Resolver um único `extends` por perfil. Mapas combinam-se por chave, valores simples do filho prevalecem. Rejeitar ciclos, chaves repetidas ou desconhecidas, pais inexistentes, versões incompatíveis e campos de segredo. Sem herança implícita de permissões de uma conta.
- `required` impede `ready` se faltar. `optional` produz aviso. As integrações nomeadas são exigidas quando declaradas. `approved` resolve para uma revisão concreta e aprovada do Agent Home. A operação fixa a revisão e o resumo do perfil. A versão das ferramentas ainda não é fixada.
- Um ficheiro vindo de um projeto é uma proposta. Só um perfil aprovado pode produzir alterações. Referências como `work` e `approved-executors` são resolvidas pela política do operador fora do checkout. Um perfil nunca pode conceder confiança a si próprio.
- A reaplicação do mesmo perfil a uma máquina pronta repete a verificação. A instalação geral das ferramentas em falta continua por implementar. Omitir uma ferramenta não autoriza a sua remoção. Atualizações destrutivas ou incompatíveis ficam visíveis no plano.

**Exemplo de decisão.** Se o fornecedor não permitir Docker, o perfil `backend` é recusado antes de criar a sessão. O mesmo destino pode aceitar `development` com aviso. Se a capacidade for desconhecida, só um ensaio explicitamente aprovado pode esclarecê-la. A falta de autenticação num agente obrigatório deixa a operação pendente sem repetir o aprovisionamento.

## Contrato de automação

`--json` produz um único documento versionado em stdout. Enviar progresso sanitizado para stderr. Exemplo sintético da primeira entrega, com observação antiga demais para recomendar um destino.

```json
{
  "version": 1,
  "command": "route",
  "source": "snapshot",
  "status": "wait",
  "observedAt": "2026-12-18T18:00:00Z",
  "data": {"task": "tests", "target": null, "preferred": "linux-box-1", "action": "wait"},
  "reasons": [{"code": "stale_observation", "machine": "linux-box-1"}],
  "nextAction": "refresh"
}
```

Códigos da CLI — `0` resultado válido, incluindo uma recomendação `wait`, `2` argumento ou perfil inválido, `3` bloqueio ou ação pessoal, `4` falha confirmada e `5` efeito incerto. Mutações aceites devolvem também o ID e a etapa. A camada de compatibilidade preserva separadamente as saídas e os códigos do Agent Home.
