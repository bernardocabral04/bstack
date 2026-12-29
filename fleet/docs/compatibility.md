# Compatibilidade com o Agent Home

[Início](../README.md) · [Plano de migração](roadmap.md) · [Consultas](queries.md)

Durante a transição, cada operação tem um único executor. O Fleet responde às consultas `list`, `inspect` e `route`. Com [inventário ativo](inventory.md), o [executor nativo](executor.md) trata `run`, `sync`, `collect`, `finish` e `gc`. A ponte preserva as instalações antigas. O [modo por perfil](workloads.md) trata `run --on` diretamente na CLI. Os dois lados passam o pedido ao outro sem shell e sem o devolver ao ponto de partida.

## Do Fleet para o Agent Home

`internal/legacy` transmite as operações que continuam no Agent Home.

```go
code := legacy.Run(args, os.Stdin, os.Stdout, os.Stderr)
```

`args` começa no comando, por exemplo `{"run", "--suite", "--", "make", "test"}`. Em modo de compatibilidade, a função executa `~/.agents/bin/agent-home fleet ARGS...` com os argumentos intactos, incluindo vazios, espaços e metacaracteres. Não interpreta as opções. Liga stdin, stdout e stderr ao processo e devolve o código dele.

| Código | Origem |
| --- | --- |
| Código do Agent Home | Saída normal, incluindo `1` dos erros do `tool.py` e `2` do argparse |
| 128 + sinal | O processo terminou por sinal, como numa shell |
| 2 | Comando fora de `legacy.Commands`. O Agent Home não é chamado |
| 1 | Recursão recusada ou saída que não chegou ao destino |
| 126 | O Agent Home existe mas não pode ser executado |
| 127 | Não existe `~/.agents/bin/agent-home` |

O SIGINT e o SIGQUIT do terminal chegam a todo o grupo. A ponte espera pelo processo em vez de terminar primeiro. O SIGTERM e o SIGHUP enviados só à ponte são reencaminhados. Um processo em segundo plano que herde a saída não bloqueia o regresso, que acontece até um segundo após o fim do comando.

A recursão é impedida de três formas.

- Os conjuntos não se cruzam. O Agent Home nunca envia `run`, `sync`, `collect`, `finish` ou `gc` para o Fleet.
- A ponte recusa um `agent-home` que seja o próprio executável do Fleet, incluindo por ligação simbólica ou física.
- A ponte define `AGENT_HOME_FLEET_BRIDGE=1` no processo filho e recusa arrancar se a encontrar. O Agent Home remove a marca antes de executar, pelo que um `fleet run` dentro de outro continua possível.

## Do Agent Home para o Fleet

O plugin `fleet` 0.1.0 do Agent Home inclui `fleet:manage` para gestão direta e a skill `fleet:query`, compatível com o contrato JSON `version: 1`. A skill só troca quem responde às consultas e remete as regras de escolha para `agent-home:fleet`. Fica fora da seleção global até ser aprovado.

`agent-home fleet` passa `list`, `inspect` e `route` para a CLI apenas quando `AGENT_HOME_FLEET_CLI` contém o caminho absoluto do executável. Sem a variável, o comportamento é o anterior. Se o ficheiro faltar, não for executável ou for o próprio Agent Home, o Agent Home deixa um aviso em stderr, retira `--json` e responde com o `tool.py`. Ao chamar a CLI, define `AGENT_HOME_FLEET_BRIDGE=1`.

| Fleet | Agent Home | Resultado |
| --- | --- | --- |
| Com `internal/legacy` | Com a fachada `bin/fleet_cli.py` | Transmissão nos dois sentidos, sem fuga da marca |
| Com `internal/legacy` | Sem a fachada | A transmissão funciona. O comando executado herda a marca e um `fleet run` aninhado é recusado com 1 |
| Qualquer versão | Com a fachada, sem a variável | Igual ao Agent Home atual |

## Verificação

Os testes funcionam sem rede e sem Agent Home. Uma cópia do binário de teste faz o papel de `agent-home`.

```sh
go test -race ./internal/legacy
GOOS=linux GOARCH=amd64 go vet ./internal/legacy
```

No Agent Home, `tests/test_fleet_cli.py` cobre a escolha do executor e uma instalação de teste com o plugin ativo.

```sh
python3 -B -m unittest discover -s tests -p 'test_fleet_cli.py'
```
