# Inventário nativo

[Início](../README.md) · [Consultas](queries.md) · [Plano de migração](roadmap.md)

O Fleet aceita um inventário próprio com `init` ou uma cópia de transição com `import`. A escolha só entra em vigor com `activate`. Até lá, as instalações antigas continuam a usar o Agent Home.

## Instalação sem Agent Home

Instala a [CLI](install.md) em cada máquina. Guarda a definição num ficheiro privado do teu utilizador, por exemplo `$HOME/frota.json` com modo `0600`. Substitui o exemplo pelo nome curto do anfitrião em minúsculas, o destino SSH e o ID local de `~/.t3/userdata/environment-id`. Cada máquina tem um nome e um ID distintos.

```json
{
  "machines": {
    "station": {
      "host": "station",
      "ssh": "station",
      "environment": "ID-DO-AMBIENTE-T3",
      "limits": {"jobs": 1, "reserve_gib": 4, "free_disk_gib": 10, "load_per_cpu": 0.75}
    }
  },
  "devices": {},
  "roles": {"desktop": "station"}
}
```

Define os quatro limites em cada máquina. Usa valores positivos para vagas e carga por CPU, e reservas de RAM e disco não negativas. Os papéis `desktop` e `heavy` são opcionais. O segundo requer Linux com `systemctl --user` e `~/.local/bin/heavy`. Se omitires `roles`, o Fleet reconhece os nomes históricos `macbook` e `linux-box-1` quando existirem. Usa `{}` para desativar ambos.

**Antes de mudar de modo**, termina os trabalhos em curso e conclui a recolha dos resultados nos dois extremos. O [executor autónomo](executor.md) tem vagas e recibos próprios. Misturar os modos pode ultrapassar a capacidade ou deixar tarefas inacessíveis. Mantém as versões e as definições coerentes em todos os destinos.

```sh
umask 077
fleet inventory init "$HOME/frota.json" --dry-run
fleet inventory init "$HOME/frota.json"
fleet inventory verify
fleet inventory activate
fleet inventory status --json
fleet list
fleet inspect station
fleet route desktop
fleet run -- /usr/bin/true
```

`init` prepara uma definição inativa. Repetir a mesma definição devolve `unchanged`. Para a substituir, usa `rollback` primeiro. A verificação e a ativação confirmam o anfitrião e o ambiente T3 local. O estado indica `data.kind = fleet`. As operações usam exclusivamente a definição guardada, sem registo local do Agent Home. Guarda uma cópia reutilizável com `fleet inventory export > frota-guardada.json` em pasta privada, com `umask 077` e um caminho novo. A opção `--to` pertence ao formato de migração.

## Importação do Agent Home

A importação copia, sem perda, três secções:

| Secção | Origem no Agent Home |
| --- | --- |
| `machines` | `fleet/machines.json`, incluindo anfitriões, IDs de ambiente T3, SSH, T3, limites e campos desconhecidos |
| `devices` | `fleet/devices.json` |
| `machineExclusions` | Campo com o mesmo nome em `config.json` |

A cópia regista também os papéis `heavy` (`linux-box-1`) e `desktop` (`macbook`) e o resumo SHA-256 da origem. Nesta modalidade os papéis são fixos para preservar a paridade.

O registo local `~/.agents/.local/machine.json` não é importado. Nesta modalidade continua a ser lido em cada consulta. A identificação da origem segue as regras das [consultas](queries.md#fontes) nos dois modos.

## Caminho e proteção

A cópia fica em `~/.local/state/fleet/inventory/inventory.json`. As cópias de segurança ficam em `backups/`, na mesma pasta. A pasta tem modo `0700` e os ficheiros `0600`. O Fleet recusa ligações simbólicas, outro dono ou permissões abertas a grupo ou outros. O conteúdo inclui endereços e IDs privados. Mantém-no na máquina de origem.

Cada escrita usa um bloqueio exclusivo do sistema e uma substituição atómica. Um segundo processo recebe `busy`. Antes de cada alteração, o ficheiro anterior é copiado para `backups/`. O Fleet guarda as 20 cópias mais recentes.

## Origem das alterações na importação

Para uma cópia importada, altera as máquinas e os dispositivos na origem. Enquanto a cópia está ativa, cada consulta recalcula o resumo do Agent Home. Se mudou desde a importação, a consulta falha com `invalid_inventory` em vez de escolher entre duas versões. Para aceitar a alteração, corre `rollback`, `import`, `verify` e `activate`.

Para tornar a cópia independente, prepara uma definição com `machines`, `devices` e `roles`. Mantém as exclusões dos agentes no Agent Home. Segue os passos de instalação acima após desativar a cópia importada.

## Migração

1. Suspende alterações ao inventário do Agent Home.
2. `fleet inventory import --dry-run` valida a origem e indica `create`, `replace` ou `unchanged`. Não cria pastas nem ficheiros.
3. `fleet inventory import` grava a cópia inativa.
4. `fleet inventory verify` compara secções, papéis e a identidade resolvida pelos dois leitores. Indica apenas nomes e tipo de diferença.
5. `fleet inventory activate` repete a verificação sob bloqueio e ativa a cópia.
6. `fleet list --json` deve devolver o mesmo resultado que antes da ativação.

`fleet inventory status` indica a leitura efetiva (`agent-home`, `fleet-inventory` ou `error`), contagens e número de cópias.

## Reverter

- `fleet inventory rollback` desativa a cópia. Sem inventário ativo, as consultas precisam de uma instalação anterior do Agent Home ou de nova ativação. Uma cópia ilegível é movida para `backups/`, porque o seu estado de ativação é desconhecido.
- `FLEET_INVENTORY=agent-home` força o Agent Home numa só execução, sem escrever nada. Outros valores são recusados.
- `fleet inventory backups` lista as cópias. `fleet inventory restore CÓPIA` valida e repõe uma delas, sempre inativa. Recusa repor sobre uma cópia ativa.

`import` também recusa substituir uma cópia ativa. Corre primeiro `rollback`.

## Exportar uma cópia importada

`fleet inventory export --json` devolve as três secções. `--to PASTA_NOVA` cria uma pasta privada com `machines.json`, `devices.json` e `machine-exclusions.json`. Este último contém o valor de `machineExclusions`, para juntar à mão em `config.json`. O destino tem de ser um caminho absoluto novo, fora de `~/.agents`, mesmo através de ligações.

## Saída

`--json` devolve `version`, `command`, `source: fleet-inventory`, `status`, `observedAt`, `data`, `reasons` e, quando útil, `nextAction`.

| Saída | Razões |
| --- | --- |
| 0 | Sucesso, incluindo `unchanged`, `already_active` e `already_inactive` |
| 2 | `invalid_arguments`, `unknown_backup`, `invalid_export_path`, `invalid_mode` |
| 3 | `not_imported`, `active_inventory`, `parity_failed`, `agent_home_changed`, `busy` |
| 4 | `invalid_inventory`, `identity_conflict`, `corrupt_native`, `unsafe_path`, `agent_home_missing`, `write_failed` |

## Limitações

- `mcpMachines` e `machineMcp` ficam no Agent Home.
- O bloqueio e a verificação de dono exigem macOS, Linux ou BSD. Noutros sistemas a cópia é recusada.

## Verificação

```sh
go test ./internal/fleet ./cmd/fleet ./executor ./internal/legacy
```

Os testes usam pastas temporárias, com e sem Agent Home, e verificam as duas formas de instalação.
