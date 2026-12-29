# Consulta da frota

[Início](../README.md) · [Plano de migração](roadmap.md)

## Fontes

Com [machine pools](machine-pools.md) configurados, as rotas de trabalho usam os grupos definidos para cada tarefa. As regras de papéis abaixo continuam a aplicar-se nas restantes rotas.

Com [inventário próprio](inventory.md), a CLI usa as máquinas, os dispositivos e os papéis do Fleet. No modo de compatibilidade, lê `~/.agents/fleet/machines.json` e `devices.json` e combina o registo opcional `~/.agents/.local/machine.json`. A entrada partilhada prevalece quando as duas identidades coincidem. Registos locais redirecionados, conflitos entre máquinas e nomes partilhados com dispositivos são recusados.

Para reconhecer a origem, o nome do anfitrião e o ID em `~/.t3/userdata/environment-id` têm de coincidir. No macOS, se o nome de rede for desconhecido, aceita-se o nome local do sistema com esse mesmo ID. O inventário próprio exige uma origem confirmada. O modo antigo permite listar sem identificar a origem, mas recusa recomendar um destino.

A sonda Go mede os recursos locais e calcula os bloqueios antes de arredondar. Com inventário ativo, a inspeção remota pede `inspect` a `~/.local/bin/fleet worker` por SSH, com prazo de 15 segundos. Quando a origem dos dados ainda é o Agent Home, a consulta remota usa o worker Python por compatibilidade. A CLI confirma o nome, o anfitrião e o ambiente T3 da resposta. A idade conta desde o início da consulta.

## Regras

| Tarefa | Preferência | Alternativa com `--urgent` |
| --- | --- | --- |
| `normal` | Origem confirmada, sem consultar capacidade | Nenhuma |
| `desktop`, `ios` | Papel `desktop` | Nenhuma |
| `tests`, `build`, `audit`, `long` | Papel `heavy` | Origem, se for diferente e tiver capacidade confirmada |
| `scheduled` | Papel `heavy` | Nenhuma |

Um papel ausente dá a razão `missing_role`. Se o destino preferido falhar, a CLI só consulta a alternativa elegível. Uma observação com mais de 60 segundos, data futura, identidade divergente ou informação insuficiente não permite selecionar esse destino. O prazo de 60 segundos é uma opção da nova CLI. A recomendação não substitui a admissão na altura de executar o trabalho.

## Automação

`--json` devolve um único documento com `version: 1`. `source` distingue `fleet-inventory`, `agent-home` e `snapshot`. A listagem inclui endereços e identificadores privados, pelo que deve ficar no ambiente de origem.

- `list` devolve `data.machines`, `data.devices` e, quando confirmada, `data.local`.
- `inspect` devolve a configuração do inventário em `data.spec` e a observação, incluindo `ageSeconds` e `blockers`.
- `route` devolve `data.task`, `preferred`, `action` e `target`. Em espera, `target` é nulo. `fallback` indica a alternativa elegível. `reasons` identifica os bloqueios por máquina, incluindo os do destino preferido quando a alternativa foi escolhida.

| Saída | Significado |
| --- | --- |
| 0 | Consulta válida, incluindo a recomendação `wait` |
| 2 | Argumentos inválidos, tarefa ou máquina de inspeção desconhecida |
| 3 | Origem sem confirmação para a escolha ou inspeção sem prova válida |
| 4 | Erro de leitura, inventário inválido ou falha na escrita de JSON |

## Verificação

Os testes Go funcionam sem Agent Home. A [amostra sintética](../testdata/snapshot.json) contém uma data antiga de propósito. A consulta de testes com essa amostra deve indicar `stale_observation`. O modo `--snapshot` nunca executa a sonda nem inicia SSH.

```sh
go test ./...
go vet ./...
go build -o bin/fleet ./cmd/fleet
./bin/fleet list --snapshot testdata/snapshot.json
./bin/fleet route tests --snapshot testdata/snapshot.json --json
```

O comparador requer o Agent Home instalado. Compara o resultado da função Python original com o do binário em Go, incluindo o destino, a ação e as razões do destino preferido. Na primeira passagem, varia a origem, a ocupação de ambas as máquinas, a tarefa e a urgência. Na segunda, compara também o inventário e recolhe uma única observação por máquina para simular ambas as origens com os mesmos dados. A cópia temporária fica numa pasta privada removida no fim.

```sh
python3 -B scripts/compare.py
python3 -B scripts/compare.py --live
```

No Ryzen, a versão c839455 reconheceu a origem Linux, reproduziu as 128 decisões sintéticas e as 32 com leituras reais e verificou o Mac por SSH. A tarefa `desktop` escolheu o Mac remoto.
