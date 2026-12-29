# Executor nativo

[Início](../README.md) · [Compatibilidade](compatibility.md) · [Plano de migração](roadmap.md)

Com um [inventário próprio ativo](inventory.md), o Fleet executa `run`, `sync`, `collect`, `finish` e `gc` em Go. Usa o mesmo executor para medir recursos e responder no destino. Não requer Python nem Agent Home.

## Escolher o executor

| `FLEET_EXECUTOR` | Executor |
| --- | --- |
| vazio | Nativo se há inventário ativo ou configuração explícita do inventário do executor. Ponte nas restantes instalações |
| `agent-home` | `~/.agents/bin/agent-home fleet ARGS...`, como antes |
| `native` | Pacote `executor`, sem arrancar o Agent Home nesta máquina |
| outro valor | Recusado com código 2. Um erro de escrita nunca volta ao modo anterior sem aviso |

O modo nativo precisa do inventário. Usa o carregador registado com `legacy.Configure` ou o ficheiro JSON indicado em `FLEET_EXECUTOR_INVENTORY`. Sem nenhum dos dois, lê o inventário ativo do Fleet, incluindo a origem Agent Home durante a migração. O caminho tem de ser absoluto e o ficheiro tem de ser regular, sem ligação simbólica. Sem inventário válido, o comando termina com 1 e não chama o Agent Home.

```sh
FLEET_EXECUTOR=native FLEET_EXECUTOR_INVENTORY=/caminho/inventario.json fleet gc local
```

A recusa por `AGENT_HOME_FLEET_BRIDGE` mantém-se nos dois modos.

## Consultar trabalhos em curso

O utilitário opcional [fleet-jobs](../scripts/fleet-jobs) lista os trabalhos do utilizador atual numa máquina do inventário. Instala-o apenas na máquina de consulta, ao lado de `~/.local/bin/fleet`. Requer Python 3 e o Fleet neste caminho em cada máquina.

```sh
install -m 700 scripts/fleet-jobs ~/.local/bin/fleet-jobs
fleet-jobs NOME --json
```

Em macOS usa `ps` e `lsof`. Em Linux consulta os descritores do executor em `/proc` e os grupos `heavy-*.scope` ativos no systemd do utilizador. O acesso remoto envia a consulta por stdin ao Python com SSH sem interação, verificação de chave e sem encaminhamento do agente. A consulta verifica o nome, o ambiente e o anfitrião devolvidos pelo inventário de destino. Não requer serviços novos nem guarda histórico.

A resposta de versão 1 contém `machine`, `host`, `environment` e até 64 entradas em `jobs`. Cada entrada indica o PID e tempo decorrido do processo principal, executável, origem, último nome da pasta e, quando identificáveis, o passo atual e uma ação de uma lista fixa. O formato de tempo segue `ps etime`. Os argumentos completos, o ambiente do processo e os caminhos completos ficam fora da resposta. O nome da pasta e os executáveis podem identificar o projeto.

Esta leitura pode perder trabalhos breves ou sem prova de associação ao executor. Compara-a com `fleet inspect` e mantém os registos de `fleet status` separados. A contagem de vagas e a lista de processos são recolhidas em momentos diferentes.

## API Go

A API de `internal/legacy` mantém-se: `Run(args, in, out, errOut) int`, `Handles`, `Commands`, `BridgeEnv` e `Executable`. Acrescenta:

| Símbolo | Função |
| --- | --- |
| `ModeEnv`, `InventoryEnv` | Nomes das variáveis `FLEET_EXECUTOR` e `FLEET_EXECUTOR_INVENTORY` |
| `Configure(func() (executor.Inventory, error))` | Regista o carregador de inventário do modo nativo. `nil` retira-o |
| `Native() (bool, error)` | Diz se o ambiente pede o modo nativo |

O pacote `executor` expõe:

```go
e, err := executor.New(executor.Config{Inventory: inv})
code := e.Main(args, os.Stdin, os.Stdout, os.Stderr) // args começa no comando
code = e.Serve(os.Stdin, os.Stdout, os.Stderr)       // worker: um pedido JSON em stdin
status, err := e.Probe()                             // recursos e bloqueios desta máquina
raw, err := e.Call("beta", "gc", map[string]bool{"apply": false})
```

`Config` aceita ainda `Home`, `State`, `Dir`, `RemoteWorker`, `Transport`, `Resources` e `Env`. O estado depende da origem do inventário. Os testes substituem o transporte, a medição e o relógio.

| Código | Significado |
| --- | --- |
| 0 | Sucesso, com o resultado em JSON indentado em stdout |
| 1 | Operação recusada ou falhada, com a mensagem em stderr |
| 2 | Argumentos inválidos, com o uso em stderr |
| código do filho | `run` devolve o código do comando |
| 128 + sinal | `run` com o comando terminado por sinal |

## Contrato do inventário

A importação do inventário entrega um `executor.Inventory`, em Go através de `legacy.Configure` ou num ficheiro com este formato:

```json
{
  "local": "alfa",
  "heavy": "beta",
  "machines": {
    "alfa": {"host": "alfa", "ssh": "alfa.exemplo", "limits": {"reserve_gib": 4, "free_disk_gib": 10, "load_per_cpu": 0.75, "jobs": 1}},
    "beta": {"host": "beta", "ssh": "beta.exemplo", "limits": {"reserve_gib": 8, "free_disk_gib": 20, "load_per_cpu": 0.75, "jobs": 2}}
  }
}
```

| Campo | Regra |
| --- | --- |
| `machines` | Pelo menos uma. Nome com `[a-z0-9][a-z0-9-]*` e diferente de `local` |
| `host` | Obrigatório e único. O worker devolve-o em `status` |
| `ssh` | Destino SSH obrigatório, sem começar por `-` |
| `limits` | Os mesmos campos e unidades do `machines.json`. `jobs` e `load_per_cpu` positivos |
| `local` | Nome desta máquina, já resolvido pela importação. Vazio recusa todos os comandos |
| `heavy` | Máquina cujos trabalhos passam por `~/.local/bin/heavy`. Vazio desativa essa via |

Este contrato de baixo nível destina-se a integrações que já resolveram a identidade local. A CLI inclui `environment` ao converter um inventário Fleet e envia esse ID ao worker. Usa `inventory init` para uma instalação autónoma.

## Comportamento mantido

O inventário próprio usa `~/.local/state/fleet/executor` e referências Git `refs/fleet/ID`. As importações mantêm `~/.local/state/agent-home` e `refs/agent-home/ID` para partilhar vagas e recibos com a versão anterior. Conclui os trabalhos antes de trocar de formato.

- **Admissão local de `run`.** Bloqueia por RAM, disco, carga e vagas, pela mesma ordem e com as mesmas mensagens. As vagas são os ficheiros `slot-N` com `flock` no diretório de estado. O filho herda o bloqueio, que é libertado quando termina, mesmo que um processo em segundo plano mantenha o descritor. Na máquina pesada conta também as unidades `heavy-*` e executa `heavy -L [-q] [-t Ns] -- COMANDO`. Uma `--suite` pode avançar quando só faltam vagas. `--runtime-seconds` só é aceite aí e com valor positivo.
- **Admissão remota.** O worker recusa pedidos para outra máquina. O `preflight` exige caminho absoluto, raiz do checkout, a mesma origem sem credenciais, uma base completa disponível e uma tarefa nova.
- **Transferências.** O patch é binário, com índice completo e sem renomeações. Recusa conflitos no índice, submódulos, ficheiros novos não declarados com `--include`, caminhos absolutos ou com `..`, nomes com possíveis credenciais, chaves privadas e patches acima de 16 MiB. Uma alteração estrutural vai para `refs/heads/fleet/ID`. A aplicação direta exige que a origem não tenha mudado.
- **Exclusões.** Os ficheiros novos do destino ficam fora até serem incluídos ou reconhecidos com `--omit`. Os ignorados não seguem.
- **Conclusão.** `finish` exige, numa tarefa `edit`, o resultado num commit verificado, incluindo após squash ou rebase. O destino guarda o prazo: imediato em `check`, 48 horas em `edit`. Repetir a mesma confirmação é idempotente e o recibo responde depois da limpeza.
- **Limpeza.** `gc` só remove cópias confirmadas cujo prazo terminou, sem ficheiros novos, bloqueios, operações Git a decorrer, branch ou commits próprios. Move a cópia para `cleanup` antes da última verificação, recusa ficheiros abertos segundo `lsof` e devolve-a ao caminho original quando a preserva. As cópias sem registo são apenas reportadas.

## Worker e dependências

Por omissão, o executor Go chama `"$HOME/.local/bin/fleet" worker` no destino por SSH. O processo recebe um pedido JSON em stdin e termina sem abrir uma porta. Aceita `inspect`, `status`, `gc`, `preflight`, `prepare`, `collect` e `finish`. O pedido contém `machine`, `environment`, `op` e `data`. No modo autónomo, o ID do ambiente de destino é obrigatório. A resposta JSON sai em stdout e os erros em stderr. A CLI nunca repete a operação noutro executor após um erro.

Para uma migração com um destino antigo, `FLEET_REMOTE_WORKER=agent-home` seleciona o worker Python de forma explícita. `FLEET_REMOTE_WORKER=native` força o worker Go também nas consultas feitas com o inventário legado. Os comandos de gestão do Agent Home, incluindo a instalação e a verificação dos perfis de agentes, ficam fora do protocolo do executor.

- **Ferramentas do sistema.** `git`, `ssh`, `lsof`, `vm_stat` e `sysctl` no macOS, `/proc` no Linux e `systemctl --user` com `~/.local/bin/heavy` na máquina pesada. Não pertencem ao Agent Home, mas o executor depende delas tal como o `tool.py`.

`run`, `sync` e `collect` locais, `finish` e `gc local` funcionam sem o Agent Home nesta máquina.

## Diferenças conhecidas

| Caso | Agent Home | Executor nativo |
| --- | --- | --- |
| `run` com o filho terminado por sinal | `256 - sinal` | `128 + sinal`, como a ponte |
| Opções abreviadas, como `--app` | Aceites pelo argparse | Recusadas com código 2 |
| Ajuda | Texto do argparse | Uso resumido em português |
| `prepare` com `kind` inválido | Aceite e recusado mais tarde pelo `gc` | Recusado logo |
| Erros de registos incompletos | Nome da chave em falta, por exemplo `'id'` | `Falta o campo id.` |
| Núcleos | `os.cpu_count()` | `runtime.NumCPU()`, que respeita a afinidade no Linux |
| Sistemas | macOS e Linux | macOS e Linux. Noutros sistemas compila e recusa `run` |

## Verificação

O ensaio Mac ↔ Ryzen usou duas instalações temporárias. O transporte desativa a multiplexação SSH por chamada para que uma ligação persistente não mantenha ocupada a vaga após a saída do trabalho. As 11 chamadas em cada sentido chegaram ao SSH real. No fim não ficou nenhum processo de multiplexação da prova.

Os testes unitários não usam rede, contas nem o Agent Home. Criam repositórios Git sintéticos em pastas temporárias, simulam a origem e o destino no mesmo processo e substituem a medição de recursos, o relógio, o `lsof` e o `exec` do `heavy`.

```sh
go test -race ./executor ./internal/legacy
GOOS=linux GOARCH=amd64 go vet ./executor ./internal/legacy
GOOS=windows go vet ./executor ./internal/legacy
```
