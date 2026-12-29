# Fleet

Manage machines, schedule work and monitor resources. The CLI, adapters, installer and monitoring service can be built from this directory. The Apple clients and historical lab reports are maintained separately.

A partir da raiz do projeto, com Go 1.23 ou posterior, compila e consulta a frota.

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

## Verification

Run these checks from this directory. The Go tests use private temporary directories. The release checker also needs the pinned Go toolchain and modules in the local cache.

```sh
(umask 077 && go test ./...)
python3 -B -m unittest discover -s monitoring/tests
python3 -B scripts/install/build_release.py check --committed
```
