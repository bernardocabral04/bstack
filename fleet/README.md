# Fleet

O Fleet gere máquinas, distribui tarefas e monitoriza recursos. Esta pasta do BStack é a origem da CLI, dos adaptadores, do instalador, da skill e do serviço de métricas. Usa a raiz `fleet/` para desenvolver, testar e preparar versões. Os inventários, as autorizações e os relatórios das instalações ficam fora deste repositório público.

A partir desta pasta, com Go 1.23 ou posterior, compila e consulta a frota.

```sh
go build -o bin/fleet ./cmd/fleet
./bin/fleet list
./bin/fleet inspect macbook --json
./bin/fleet route tests
./bin/fleet route build --urgent --json
```

- `list` distingue as máquinas de execução dos dispositivos físicos e assinala a origem reconhecida.
- `inspect` verifica a identidade, mostra a idade da leitura e os bloqueios de recursos. Uma máquina ocupada pode ser inspecionada.
- `route` recomenda `local`, `remote` ou `wait`. A escolha é feita em Go. Com o inventário ativo, a sonda de recursos corre no próprio Fleet. Ver [regras, JSON e testes de equivalência](docs/queries.md).

## Verificar a instalação e os projetos

`fleet version --json` identifica o executável instalado e os resumos do pacote. A publicação das fontes não altera a instalação. Para ativar uma versão segue o [guia de instalação](docs/install.md). As referências a instalações anteriores nos guias são históricas.

- Consulta a [skill de operação](plugin/skills/manage/SKILL.md) para confirmar a admissão e acompanhar uma execução pelo recibo.
- `fleet cloud` cria e mantém [máquinas da cloud no T3 Code](docs/cloud-machines.md), com os contextos, as skills e os pools de um perfil do Agent Home.
- `fleet cloud-check status` consulta a política local de verificações de projetos. O envio de trabalho depende da autorização do operador em `~/.config/fleet/cloud-checks.json`. Mantém esse ficheiro privado.
- Para ensaios offline usa os simuladores e os programas de teste dos adaptadores. Os lançadores de teste ficam fora dos pacotes de instalação.

## Experimentar a gestão

```sh
./bin/fleet create anthropic --profile development --dry-run
./bin/fleet create anthropic --name a --simulate --request-id demo-a
./bin/fleet create openai --name b --simulate --request-id demo-b
./bin/fleet mesh verify --simulate --request-id demo-proof
./bin/fleet status --simulate
```

O plano mostra os bloqueios reais sem fazer alterações. Os outros quatro comandos usam o simulador. [Guia de operação](docs/operations.md) · [Perfis mínimos](examples/pilot.yaml) · [Transição do Agent Home](docs/compatibility.md).

| Responsável | O que fica a seu cargo |
| --- | --- |
| Fleet | Inventário, recursos, filas, escolha do destino, configuração da máquina, transporte privado, saúde, recuperação e retirada. |
| Agent Home | Configuração dos agentes, contextos, plugins e distribuição das skills de operação do Fleet. Mantém o comando antigo durante a transição. |
| T3 e Gateway | Projetos, conversas, execução delegada, emparelhamentos, permissões efetivas e MCPs. O Fleet verifica o resultado de cada integração. |
| Adaptadores | Diferenças entre máquina local, SSH, Anthropic e OpenAI. Cada um declara as operações que consegue executar e comprovar. |

## Verificação

Os testes Go usam pastas temporárias privadas. O verificador precisa do Go 1.26.6 e dos módulos na cache local.

```sh
(umask 077 && go test -timeout 25m ./...)
python3 -B -m unittest discover -s monitoring/tests
python3 -B -m unittest discover -s scripts/install
python3 -B -m unittest discover -s adapters/openai/tests
python3 -B -m unittest discover -s adapters/anthropic/tests
python3 -B scripts/install/build_release.py check --committed
```
