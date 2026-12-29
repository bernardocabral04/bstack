# Gestor persistente como serviço

[Início](../README.md) · [Instalação](install.md) · [Operação](operations.md#reserva-do-gestor) · [Renovação CPA](renewal.md) · Ensaio RC33 · launchd real, RC34 · Duas falhas, RC54 · Limites e vigilância, RC60

O [serviço](../scripts/service/fleet_service.py) mantém um `fleet daemon` por utilizador, em macOS (LaunchAgent) ou Linux (`systemd --user`). Valida antes de ativar, retoma o trabalho depois de perder o gestor ou a máquina, integra a renovação CPA e o transporte, e pode ser retirado sem restos. Só usa a biblioteca padrão do Python 3.9 ou posterior.

Não altera a política, o inventário, credenciais, contas ou adaptadores. Nenhuma instalação do Fleet o ativa sozinha.

## Antes de instalar

1. Instala uma versão do Fleet com o [instalador](install.md). A versão tem de suportar `FLEET_DAEMON_RESUME`. O plano confirma-o num HOME vazio e recusa as anteriores.
2. Define `manager` na política privada, como na [reserva do gestor](operations.md#configurar), ou cria a [política mínima](#política-mínima-e-reversão). A primeira escrita associa o inventário a esse ID. O serviço nunca acrescenta esta secção por ti.
3. Retira a unidade criada por `fleet_install.py --service`, se existir. O plano recusa dois gestores na mesma conta.
4. Em Linux, para arrancar com a máquina e sobreviver ao fim da sessão, ativa `loginctl enable-linger`. No Mac o LaunchAgent só arranca depois de iniciares sessão.

## Proteção de turnos Codex

Na RC56, as alterações planeadas pelo utilitário do serviço verificam os bloqueios do cliente e do supervisor em `~/.local/state/fleet/openai/cli`. Mesmo com `--force`, um turno ativo impede a paragem. Espera pela conclusão ou usa `fleet job cancel-turn ID` e confirma o resultado antes de repetir. A proteção aplica-se ao diário local existente. Uma queda abrupta do gestor ou uma paragem direta por systemd pode terminar o supervisor sem cancelar a tarefa cloud.

## Comandos

Desde RC33.3, o pacote inclui o utilitário no prefixo da CLI. Para versões anteriores que já suportem a retoma, usa `scripts/service/fleet_service.py` no checkout. A unidade mantém uma cópia própria do supervisor.

```sh
umask 077; unset CPA_POOL_KEY
s="$HOME/.local/opt/fleet/current/libexec/fleet_service.py"
python3 -IB $s install --cpa-renew worker-03,worker-04          # plano, não escreve
python3 -IB $s install --cpa-renew worker-03,worker-04 --apply
python3 -IB $s health --json
python3 -IB $s restart                                          # depois de atualizar o Fleet
python3 -IB $s rollback --apply                                 # repõe a configuração anterior
python3 -IB $s uninstall --apply
```

| Opção de `install` | Efeito |
| --- | --- |
| `--mode auto` | Por omissão. `watch` se `replica.site` for `reserve`, `start` nos restantes casos. Reavaliado em cada arranque |
| `--mode watch` | Observador na autoridade de um [agendador remoto](operations.md#agendador-remoto) |
| `--cpa-renew NOMES` | Define `FLEET_DAEMON_CPA_RENEW`. O verificador e cada máquina continuam a precisar de [autorização própria](renewal.md#ativar) |
| `--transport-home PASTA` | Define `FLEET_DAEMON_TRANSPORT_HOME` para [recuperar o transporte](operations.md#recuperar-o-transporte-no-gestor) |
| `--idle` | [Sem trabalho](#sem-trabalho-autorizado). Recusa uma política que autorize algo e limita os recursos |
| `--monitor` | [Vigilância](#vigilância) de minuto a minuto, noutro processo |
| `--notify PROGRAMA` | Programa que recebe os alertas. Exige `--monitor`. Vazio retira-o |
| `--no-start` | Escreve os ficheiros sem ativar |
| `--python`, `--prefix` | Python da unidade e prefixo do Fleet |

Para mudar uma opção, repete `install` com todas as opções pretendidas. `--idle`, `--monitor` e `--notify` são a exceção: se as omitires mantêm-se, para uma atualização nunca as retirar em silêncio. Para sair usa `--no-idle`, `--no-monitor` ou `--notify ""`. Se o gestor novo não ficar saudável, o programa repõe a configuração anterior e volta a ativá-la. Uma instalação interrompida bloqueia a seguinte até `rollback --apply`. Se alteraste um ficheiro gerido, `rollback` e `uninstall` recusam sem `--force`.

`stop`, `restart`, `rollback` e `uninstall` recusam parar durante uma operação ou renovação em curso, porque isso pode deixar o resultado incerto. Esperam até 20 segundos que termine. `--force` aceita esse risco. `stop` dura até ao próximo arranque da máquina ou da sessão.

Saída: 0 concluído, 2 recusado, 3 plano com bloqueios, 4 ficheiro alterado depois da instalação, 5 falha na ativação.

## Sem trabalho autorizado

Com `--idle`, o serviço mantém a titularidade e a fila mas não executa nada. Usa-o enquanto não houver fornecedores aprovados.

- **Política.** O plano e cada arranque recusam qualquer chave preenchida além de `version` e `manager`, incluindo um orçamento acima de zero ou uma chave que esta versão desconheça. Se a política for alargada com o gestor a correr, o serviço para-o em cerca de um segundo e fica `down` até a política voltar atrás ou reinstalares com `--no-idle`. Um efeito já começado termina primeiro.
- **Pedidos.** Continuam a entrar na fila e passam a `blocked` antes do primeiro passo. Aprovar um fornecedor mais tarde não os executa. Só `operation resume` os volta a avaliar.
- **Recursos em Linux.** 256 MiB sem swap, 128 tarefas, meio CPU, 1024 ficheiros e só sockets locais. O gestor não consegue abrir ligações IP. O kernel impõe estes limites ao gestor e a tudo o que ele lance.
- **Recursos no Mac.** Prioridade reduzida e 1024 ficheiros. O launchd não tem um teto de memória. `health` mede o serviço e avisa acima de 256 MiB.

Um adaptador não cabe nestes limites. Antes de aprovares o primeiro fornecedor, reinstala com `--no-idle`, o que também os retira.

## Vigilância

`--monitor` instala uma segunda unidade que faz uma passagem por minuto, `fleet_service.py monitor`. Corre à parte do serviço e por isso nota a sua queda. Compara `health` e, nas versões que o têm, [`fleet monitor`](rc56-monitoring.md) com a passagem anterior.

| Mudança | Quando |
| --- | --- |
| `opened` | Um problema do serviço em duas passagens seguidas ou um alerta novo da CLI com gravidade `warning` ou `critical`. `service_down` é crítico |
| `resolved` | O problema deixou de se ver. Um alerta da CLI só fecha com uma leitura completa |
| `event` | O gestor foi substituído entre duas passagens, mesmo que já esteja saudável |

Cada mudança fica em `service/alerts.jsonl` antes de ser entregue. O programa de `--notify` recebe por stdin `{"version": 1, "events": [...]}` e tem de terminar com 0. Caso contrário, a passagem seguinte repete a entrega, até 200 mudanças guardadas. Uma entrega aceite cuja confirmação se perca pode repetir-se. O programa fica fixado por SHA-256 e deixa de correr se mudar. As mensagens podem conter IDs de pedidos.

```sh
python3 -IB $s monitor --test    # entrega um alerta de ensaio
python3 -IB $s monitor           # uma passagem, 3 se houver alertas abertos
```

`health` indica `monitor.coverage`. `service+cli` cobre o serviço e a fila. `service` significa que a versão ativa não tem `fleet monitor`, como a RC33.3, e que os pedidos recusados não geram alertas. Sem uma passagem há cinco minutos, `health` fica `degraded`. `stop` para também a vigilância. Durante uma alteração do serviço, a passagem não avalia nada.

### Verificar o gestor a partir de outro computador

A vigilância local para se o computador se desligar. O [observador](../scripts/service/observe.py) consulta o supervisor instalado e o titular por SSH a partir de outro computador. Usa o nome SSH conhecido e o ID esperado do gestor. Requer a instalação no prefixo predefinido, relógios sincronizados e um gestor com prazo de falha de 60 segundos.

```sh
python3 -IB scripts/service/observe.py linux-box-2 fleet-linux-box-2 --idle
```

O código 0 confirma a mesma época nas duas leituras, um sinal nos últimos 60 segundos e vigilância nos últimos cinco minutos, sem alertas abertos ou por entregar. `--idle` exige a proteção da política mínima. Acrescenta `--queue` para exigir também a cobertura da fila.

O código 3 indica que a verificação falhou. `unreachable` pode significar perda da máquina, da rede ou do acesso SSH. `epoch_unconfirmed` pode ocorrer durante uma passagem de titularidade. O resultado de uma leitura nunca autoriza a promoção de outro gestor. O comando termina após uma passagem, sem criar um agendamento ou enviar alertas.

## Política mínima e reversão

[authority.py](../scripts/service/authority.py) corre a partir do checkout. Cria uma política com orçamento zero e nada aprovado, e guarda o inventário anterior. Recusa se já houver política, serviço, outro gestor ou operações por concluir.

```sh
a=scripts/service/authority.py
python3 -IB $a plan --id NOME
python3 -IB $a prepare --id NOME --apply
python3 -IB $a undo              # plano
python3 -IB $a undo --apply      # depois de fleet_service.py uninstall --apply
```

**Apagar só a política não reverte a ativação.** Depois da primeira escrita, o inventário pertence ao gestor e `fleet status` passa a responder `invalid_policy`. `undo` repõe a base com o conteúdo exato que tinha, ou como inventário por criar, e só depois retira a política. Recusa se entretanto houve máquinas, trabalhos ou operações com efeitos. Os pedidos recusados não impedem, e ficam na cópia. Guarda a base, a política e o registo em `~/.local/state/fleet/authority/`.

Uma política mínima criada à mão também pode ser desfeita, desde que não autorize trabalho e o inventário nunca o tenha tido.

## Saúde

`health` só observa. Compara o supervisor, os processos, os ficheiros instalados e `fleet daemon status`.

No código do RC34, quando o gestor local é titular, `health` também consulta `fleet status`. Se alguma operação tiver resultado incerto, mostra um aviso e lista os IDs em `uncertainOperations`. Consulta `fleet operation get ID` antes de decidir como proceder. O aviso mantém o estado do gestor e o código de saída. A consulta tem cinco segundos de limite e uma falha de leitura gera um aviso. Num agendador remoto, consulta `fleet status` na autoridade. A RC33.3 instalada ainda exige essa consulta manual em ambos os modos.

| Estado | Significado | Saída |
| --- | --- | --- |
| `holding` | Este serviço é o titular. A época do processo coincide com a do inventário | 0 |
| `waiting` | Outro gestor é o titular, ou a reserva está à espera. Lê os avisos | 0 |
| `degraded` | O processo existe, mas falta titular ou reserva confirmada, há uma autorização CPA parada ou a menos de 30 minutos do fim, ou um ficheiro mudou | 3 |
| `down`, `absent` | Sem processo ou sem instalação | 4 |

`lastExit` indica a razão da última paragem e `nextAt` a próxima tentativa. O registo fica em `~/.local/opt/fleet/service/service.log`, com rotação a 1 MiB.

### Proteção

Com `replica` na política, `health` inclui `replica.protection`, lido com `fleet replica health`. Esta consulta não escreve. Se a reserva não responder, espera no máximo o prazo de falha, até 25 segundos.

| `protection` | Significado | O que fazer |
| --- | --- | --- |
| `passive` | Esta é a reserva. `watching: true` confirma que o Fleet leu a réplica e espera pela eleição. Um aviso indica se falta o plano `protection` | Nada |
| `confirmed` | O titular tem uma cópia exata na reserva | Nada |
| `pending` | Há uma revisão por confirmar. É normal por instantes | Se persistir sem gestor ativo, vê o registo |
| `replacing` | Promovida e a preparar a sucessora. A fila está parada e só existe uma cópia. `replacementStage` indica a etapa e `awaitingEvidence` um pedido à espera de prova | Se persistir, confirma o destino no fornecedor. Não cries outro |
| `single` | Titular sem reserva | [Reconstrói a reserva](operations.md#reconstruir-a-reserva-após-uma-promoção) |
| `unreachable`, `diverged` | A reserva não responde ou tem outra revisão. O gestor não escreve | Verifica a reserva antes de intervir. Pode ter sido promovida |
| `superseded` | A reserva foi promovida. O serviço suspende-se e esta origem nunca volta a ser titular | `uninstall`. Reutiliza a máquina só com um HOME novo |
| `unseeded` | O par não foi inicializado | [Prepara a réplica](operations.md#arranque-e-recuperação) |

`replacing`, `single`, `unreachable` e `diverged` contam como `degraded`. Se o processo estiver entre tentativas, o estado é `down` com o mesmo diagnóstico.

## Reposição automática da reserva

Instala o serviço em todos os nós do par. A origem usa `start` e a reserva `watch`, ambos escolhidos por `--mode auto`. Cada reserva precisa do seu próprio [plano `protection`](operations.md#proteção-automática-da-reserva) para criar a seguinte. A cadeia termina na primeira reserva sem plano.

1. Quando a origem falha, a reserva promove-se, cria a sucessora e só retoma a fila depois de ela estar armada. Se o gestor morrer a meio, o serviço volta a arrancá-lo e o Fleet consulta o pedido já registado.
2. Sem prova da sucessora, a fila continua parada. O serviço repete só a consulta, com espera de 5 a 60 segundos. `stop` e `restart` recusam interromper esta fase.
3. Um titular que perdeu a confirmação de uma revisão volta a enviar os mesmos bytes no arranque seguinte. Antes era preciso `fleet replica sync`. Uma reserva já promovida recusa-os.

O adaptador que ativa a sucessora tem de instalar o serviço no nó novo, e não só arrancar `fleet daemon watch`. Caso contrário, a segunda falha encontra um observador sem supervisão. A ativação corre `install --mode watch --apply --json`, que só termina depois do sinal `fleet-watch-ready`. Para consultar uma ativação, exige em `health --json` o estado `waiting`, `watching: true`, `replica.protection: "passive"` e `replica.id` igual ao par. O `digest` do pedido compara-se antes de instalar, porque a revisão avança logo a seguir. O fornecedor do ensaio é um exemplo.

## Retoma

O supervisor do sistema mantém o processo do serviço e este mantém um único `fleet daemon`, com ambiente limpo.

- **Perda do gestor ou corte de energia.** O inventário ainda indica o titular perdido. O gestor seguinte observa-o durante um `failoverSeconds` completo e só depois o substitui, com a mesma comparação atómica de uma reserva. Um titular vivo nunca é substituído.
- **Paragem ordenada.** Liberta a titularidade. O arranque seguinte assume-a sem esperar.
- **Efeito sem recibo.** Conserva a [reserva original de oito minutos](operations.md#durante-a-falha). Depois só faz a consulta segura do adaptador ou fica em `uncertain`.
- **Fim de sessão ou perda só do serviço, no Mac, com um efeito em curso.** O launchd termina também o gestor e o adaptador. O gestor regista `uncertain` com `invalid_receipt` antes de sair e o seguinte não retoma a operação sozinho. Usa `fleet operation get ID` e depois `fleet operation resume ID`. Numa criação ou adoção, `resume` só consulta o adaptador, sem repetir o pedido.
- **Renovação interrompida.** A intenção fica gravada antes da chamada, como `renewal_in_flight`. O sucessor na mesma máquina espera cinco minutos antes de voltar a consultar o verificador, que reconcilia sem emitir de novo. Se a intenção não puder ser gravada, não há chamada.
- **Falhas repetidas.** A espera duplica de 5 segundos até 5 minutos e o serviço não desiste. Uma política inválida volta a ser avaliada sem intervenção.
- **`transport_recovery_blocked`.** É uma paragem deliberada do Fleet. O serviço fica suspenso, mesmo após reiniciar a máquina. Resolve a causa e usa `resume`.
- **Atualização do Fleet.** `service.hold` adia o arranque. Um executável diferente do manifest nunca corre. A versão nova só entra em uso depois de `restart`.

### `FLEET_DAEMON_RESUME`

O serviço define esta variável com o caminho de um relatório privado, `service/manager.json`. Sem ela, `daemon start` e `daemon watch` funcionam como antes.

| Situação | Sem a variável | Com a variável |
| --- | --- | --- |
| `start` com titular perdido | `busy`, até outro processo o substituir | Observa e substitui |
| `start` com agendador remoto e titular ativo | `busy` | Espera. Só a autoridade elege um sucessor |
| `start` numa réplica passiva | `busy` | `busy`. Só `watch` a pode promover |
| `watch` sem titular | Espera | Espera, exceto numa réplica já promovida, cuja origem está bloqueada para sempre |

Nos dois casos, a renovação passa a usar a política em vigor em cada ciclo. Uma aprovação retirada deixa de contar sem reiniciar o gestor.

## Limites

- A reposição só começa com uma promoção. Se a reserva desaparecer com o titular vivo, o titular para de escrever. Não consegue distinguir essa perda de uma partição em que ela se promoveu. A decisão é do operador.
- Entre a promoção e a ativação da sucessora só há uma cópia. Perder o disco nesse intervalo perde o inventário. A origem antiga está bloqueada e não serve de recurso.
- Se o titular parar de forma ordenada, ou se perder entre a ativação da sucessora e a sua primeira época, o inventário fica sem titular. A reserva não se promove sozinha nesse caso.
- A morte só do processo titular pode acabar em promoção da reserva e consumir um plano, mesmo que o serviço o reinicie.
- `health` descreve o próprio nó. Consulta os dois lados para saber se a próxima falha também tem sucessora.
- O serviço recupera na mesma máquina. Para sobreviver à perda da máquina ou do disco é preciso a [réplica](operations.md#réplica-do-inventário).
- Com réplica, a reserva conta o prazo desde o último sinal da origem. Se a origem cair, a reserva tende a promover-se antes de a origem retomar. O serviço antigo fica então em `request_conflict` e nunca volta a ser titular.
- Um agendador remoto precisa de um `watch` ativo na autoridade para recuperar de uma perda.
- Sem `--monitor`, `health` não avisa ninguém. Precisa de um consumidor que o chame.
- `--idle` protege de uma aprovação por engano, não de quem controla a conta: a política, o serviço e a CLI pertencem ao mesmo utilizador. Um pedido que entre na fila no segundo em que a política é alargada pode ainda começar.
- **Um utilitário anterior instala por cima sem avisar.** Perde os limites e deixa a unidade de vigilância órfã. Antes de ativar um pacote cujo `fleet_service.py` não conheça `--idle`, reverte ou retira o serviço com o utilitário atual.
- Acrescenta `--idle` e `--monitor` antes de ativar uma versão nova com o [programa de ativação](rollout.md). Feito depois, a reversão dessa ativação fica recusada, mesmo que revertas primeiro o serviço.
- O bloqueio de `stop` é uma verificação prévia. Uma operação pode começar logo a seguir.
- O `launchd` real só foi exercido num laboratório, com carregamento e saída do serviço pedidos pelo ensaio. O início de sessão, a suspensão e o reinício do Mac continuam por provar.

## Testes

```sh
unset CPA_POOL_KEY; umask 077
python3 -B -m unittest discover -s scripts/service
go test -count=1 -run 'Manager|Renewal|Repl|Supervised|WatchReady' ./internal/control
go build -o /tmp/fleet-lab ./cmd/fleet
python3 -B tests/cloud/rc33/service/rehearse.py /tmp/fleet-lab          # cerca de um minuto
python3 -B tests/cloud/rc33/service/rehearse.py /tmp/fleet-lab --long   # inclui a reserva de oito minutos
python3 -B tests/cloud/rc54/service/rehearse.py /tmp/fleet-lab          # duas falhas seguidas, cerca de dois minutos e meio
python3 -B -m unittest discover -s tests/cloud/rc54/service             # auditor do ensaio RC54
python3 -B -m unittest discover -s tests/cloud/rc34/service             # proteções do ensaio RC34
python3 -IB tests/cloud/rc60/manager/rehearse.py run PACOTE.tar.gz      # limites, vigilância e reversão com o supervisor real, cerca de oito minutos
python3 -B scripts/rc34_service.py run                                  # launchd real, só no Mac, cerca de três minutos
```
