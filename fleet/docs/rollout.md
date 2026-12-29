# Ativar e reverter uma versão

[Início](../README.md) · [Instalação](install.md) · [Serviço](service.md) · Ensaio RC56 · Ensaio RC57 · Candidata RC60

No ensaio da RC116, só a comparação preliminar na Linux Box 2 aceita o avanço conjunto de `heartbeat` e `leadership.pulse`, com todos os restantes bytes iguais. Após a paragem, o ensaio exige cópia restaurável exata e exclui escritas concorrentes durante a troca. O ensaio usou uma fila vazia e uma ligação privada. A janela da RC115 terminou e não autoriza ativação.

A simulação da RC115 admitiu a Linux Box 1 ocupada com prioridade reduzida e 1 GiB de RAM. Os três planos ficam guardados fora do percurso de ativação. Na Linux Box 2, o avanço de `heartbeat` e `leadership.pulse` causou `backup_mismatch`. Preservar este bloqueio até validar a consistência da cópia durante a troca.

O coordenador da RC114 parte dos dois ficheiros já recolhidos e dos quatro relatórios da RC109.1. A consulta é só de leitura. Com janela confirmada, um lote novo prepara as duas cópias, verifica o restauro e ensaia três planos. A ativação continua separada. Não repetir a recolha do diário.

A revisão da RC113 verifica os pacotes da RC109.1, os relatórios das três máquinas e o diário da RC87.1. A Linux Box 1 continua apenas como executora. A revisão exige cópias restauráveis recentes dos gestores na Linux Box 2 e no Mac. O comando de revisão é só de leitura.

O [programa de ativação](../scripts/install/rollout.py) trata uma máquina de cada vez. Junta numa só operação reversível o [instalador](install.md), as skills no Agent Home e nos plugins do Claude e do Codex, e o [serviço](service.md). Se um passo falhar, repõe a versão anterior. Usa os programas do pacote candidato, o Python 3.9 ou posterior e nenhuma rede, credencial ou `sudo`.

Corre-o a partir do checkout ou das fontes congeladas em `src/`. Sem `--apply`, `activate` e `rollback` só mostram o plano.

## Preparar a candidata

Uma candidata só vale para as fontes de onde saiu. Se o checkout mudou, reconstrói e volta a provar com uma versão nova. O programa da RC60 corre no Mac, congela a base numa árvore Git privada, constrói os pacotes de macOS e Linux e prova-os nas duas máquinas em instalações descartáveis.

```sh
umask 077; unset CPA_POOL_KEY
v=0.2.0-rc60.N          # uma versão ainda não usada
python3 -IB tests/cloud/rc60/distribution/candidate.py ~/.fleet-$v --version $v \
  --active ~/.local/state/fleet/releases/0.2.0-rc33.3 --linux linux-box-2
```

Termina com 0 só se a construção se repetir byte a byte, o pacote passar os testes depois de extraído e a versão em uso voltar intacta. Os pacotes ficam em `candidata/`, que serve de `--to` ao [condutor](#várias-máquinas), e o relatório em `resultado.json`. Ver `drift` no relatório antes de ativar.

## Percurso

Para habilitar `fleet:manage` pela primeira vez, segue [Agent Home](#agent-home) depois de instalar uma versão com a skill. Nas atualizações, o exemplo abaixo mantém os plugins já instalados.

```sh
umask 077; unset CPA_POOL_KEY
r=scripts/install/rollout.py
de=PACOTE_ATIVO.tar.gz
para=PACOTE_CANDIDATO.tar.gz

python3 -IB $r diagnose
python3 -IB $r rehearse --from "$de" --to "$para" --out ensaio.json
python3 -IB $r activate "$para" --sha256 RESUMO --rehearsal ensaio.json
python3 -IB $r activate "$para" --sha256 RESUMO --rehearsal ensaio.json --apply
python3 -IB $r diagnose
python3 -IB $r rollback            # plano
python3 -IB $r rollback --apply
```

1. `rehearse` corre os [passos de dados](install.md#ensaiar-a-atualização-e-a-reversão) e depois a ativação completa num HOME descartável, com uma interrupção a meio e a reversão. Omite `--from` só numa máquina sem Fleet.
2. `activate` exige, no HOME da conta, um relatório aprovado para o mesmo pacote de partida, o mesmo candidato e o mesmo sistema. Num HOME isolado não o pede.
3. Depois de aplicar, abre sessões novas do Claude e do Codex. As que já estavam abertas conservam a skill anterior.

| Opção de `activate` | Efeito |
| --- | --- |
| `--agent-home` | Escreve a declaração e a seleção global no clone local. Reservar esta opção para ensaios isolados. Ver [Agent Home](#agent-home) |
| `--harness claude`, `--harness codex` | Instala o plugin nativo. Um plugin já instalado é sempre renovado |
| `--service` | Instala o serviço se ainda não existir. Um serviço existente é sempre atualizado com as mesmas opções |

`activate` recusa começar com operações ou trabalhos em curso, com [turnos Codex em curso](#turnos-codex-em-curso), com um serviço pouco saudável, com outra ativação por concluir ou se o pacote não tiver as skills pedidas. Cria sempre o lançador e atualiza os pins já geridos da política.

Só termina com sucesso depois de confirmar a integridade da instalação, a preservação dos dados, a versão das skills em cada cliente e o caminho do agente. Este último procura `fleet` pelo PATH numa shell simples e na shell de login, corre-o e confirma que a CLI conhece cada comando em código que a skill manda usar.

## Várias máquinas

O [condutor](../scripts/install/machines.py) corre no Mac e usa o `rollout.py` em cada máquina, uma de cada vez. Leva os pacotes por uma única ligação SSH para uma pasta privada temporária e retira-a no fim. `NOME` é a própria máquina e `NOME=DESTINO` um destino SSH.

```sh
umask 077; unset CPA_POOL_KEY
m=scripts/install/machines.py
maquinas="linux-box-2=linux-box-2 linux-box-1=linux-box-1 macbook"
opcoes="--to PASTA_CANDIDATA --reports PASTA_PRIVADA"
via='~/.agents/bin/agent-home fleet run --'

python3 -IB $m check linux-box-2=linux-box-2 --from PASTA_ATIVA $=opcoes --via "$via"
python3 -IB $m check linux-box-1=linux-box-1 --from PASTA_ATIVA $=opcoes --rehearsed-on linux-box-2
python3 -IB $m check macbook --from PASTA_ATIVA $=opcoes --via "$via"
python3 -IB $m activate $=maquinas $=opcoes            # plano
python3 -IB $m activate $=maquinas $=opcoes --apply
python3 -IB $m diagnose $=maquinas
python3 -IB $m rollback $=maquinas --apply             # pela ordem inversa
```

A sintaxe `$=` é do zsh. As pastas são as de `build_release.py`, com um pacote por sistema. O exemplo atualiza os serviços já instalados. Para instalar um serviço novo, consulta as [condições do gestor](#condições-para-o-serviço-permanente) antes de acrescentar `--service`.

1. `check` diagnostica, ensaia e planeia sem alterar a instalação. Deixa um relatório por máquina. `--rehearsed-on` reutiliza o ensaio de outra máquina com o mesmo sistema, os mesmos pacotes e os mesmos programas.
2. `activate` confirma os relatórios de todas antes de mudar a primeira. Recusa se o pacote, as opções ou os programas mudaram. Uma compilação nova exige outro `check`.
3. Cada máquina só conta depois de um diagnóstico sem divergências. À primeira falha para e indica as que já ficaram ativas. Não as reverte sozinho.
4. Se a ligação cair, a ativação continua na máquina. Espera e corre `diagnose`. Só usa `rollback --apply` se a ativação continuar por concluir. Uma pasta temporária que fique para trás é indicada e pode ser apagada.

### Condições para o serviço permanente

`--service` exige `manager` na política privada de cada máquina. A política mínima ensaiada foi `{"version": 1, "manager": {"id": "lab", "failoverSeconds": 4}}`. Em uso usa 60 segundos. A escolha entre gestores locais e uma [réplica](operations.md#réplica-do-inventário) é do operador e tem de ficar feita antes. Sem política, ativa só a CLI e os plugins, sem `--service`. Mais tarde acrescenta-a e instala o serviço com o [utilitário próprio](service.md#comandos). Nesse caso `rollback` recusa até retirares o serviço com `fleet_service.py uninstall --apply`.

### Agent Home

A origem global de `fleet:manage` é `~/.local/opt/fleet/current/plugin/skills`. O Agent Home distribui a declaração `linked` por Git. Alterar cada clone com `--agent-home` antes da publicação bloqueia a sincronização automática.

1. Na primeira instalação, segue o procedimento da RC61. Declara a origem e o âmbito antes de ativar. A publicação no Agent Home requer autorização. Confirma a revisão nas máquinas antes de instalar os plugins com [clients.py](../scripts/install/clients.py).
2. Nas atualizações, `current` passa a apontar para a nova skill e `activate` renova os plugins existentes. Revê o plano de `agent-home fleet apply` antes de atualizar os menus do T3, porque a troca de executáveis pode interromper conversas.
3. Confirma que `clients.py status` termina com código 0 e sem avisos em cada máquina e que sessões novas do Claude e do Codex listam `fleet:manage`.

Se precisares de voltar a uma versão sem skills, segue primeiro a retirada dos plugins.

## O que o pacote precisa de trazer

A ponte exige uma única pasta `skills/` com um `SKILL.md` por skill. Para os plugins nativos, a raiz do pacote inclui também:

| Ficheiro | Conteúdo |
| --- | --- |
| `.claude-plugin/marketplace.json` | Marketplace `fleet` só com o plugin `fleet` |
| `.agents/plugins/marketplace.json` | O equivalente para o Codex |
| `plugin/.claude-plugin/plugin.json`, `plugin/.codex-plugin/plugin.json` | Nome `fleet` e a versão do pacote |
| `plugin/skills/NOME/SKILL.md` | A skill |

A RC56.5 traz a skill `fleet:manage` e os manifestos dos clientes. A RC55.3 não os inclui. Pode ser ativada sem `--agent-home` nem `--harness` e o diagnóstico avisa que os agentes só têm a CLI.

O `manifest.json` declara em `stateSchema` o maior formato da base do coordenador que a CLI lê. O valor vem de `STATE_SCHEMA` em `fleet_install.py`, atualmente 14. Ao acrescentar um formato a `State.schemaVersion`, em `internal/control/jobs.go`, atualiza os dois. `build_release.py check` e `build` recusam se diferirem. A instalação direta e a reversão verificam o formato das duas bases, `live` e `simulation`, antes de mudar a versão. Um pacote sem declaração só é admitido até ao formato 8. A partir do 7 é obrigatório o árbitro.

## Diagnóstico

`diagnose` não altera nada. Termina com 5 se houver divergências. Os avisos não mudam o código.

| Parte | Divergência |
| --- | --- |
| Instalação, lançador, processo | Ficheiros alterados, ligação para outro sítio, processo ainda na versão antiga |
| PATH, agente | Outra CLI antes da ativa, numa shell simples ou de login |
| Política | Adaptadores fixados noutra versão |
| Agent Home | `AGENT_HOME_FLEET_CLI` para outro executável, skills de uma cópia local ou plugin fora da seleção |
| claude, codex | Cópia das skills de outra versão ou marketplace noutra pasta |
| Serviço | Supervisor ou gestor de outra versão, ou falta de saúde |
| Ativação | Ativação ou reversão por concluir |

Com `--release` e `--release-sha256` compara também com o manifesto da versão. Para várias máquinas usa [`compare`](install.md#comparar-máquinas-e-imagens).

## Reversão

`rollback` desfaz a última ativação. Para o serviço, retira os plugins, repõe os ficheiros do Agent Home com o conteúdo e as permissões anteriores, reverte o instalador, reinstala os plugins da versão anterior se existiam e volta a arrancar o serviço. Compara os dados antes e depois.

Se o processo morrer a meio, da ativação ou da reversão, repete `rollback --apply`. Recusa antes de alterar algo quando o `config.json` do Agent Home mudou depois da ativação, há uma instalação posterior ou o serviço foi reinstalado. Não tem `--force`. Também recusa nestes casos:

| Bloqueio | Regra | O que fazer |
| --- | --- | --- |
| Formato da base | A versão anterior tem de declarar um `stateSchema` igual ou superior ao da base. A declaração só conta se o manifesto e a CLI forem os que foram instalados. Um pacote sem declaração só recebe bases de formato 1 a 8, e a partir do 7 precisa do árbitro. A RC33.3 não o traz: deixa de ser possível voltar a ela depois do primeiro trabalho com árbitro, reserva de migração, autorização de envio ou projeto | Fica na versão atual ou instala uma que leia o formato |
| Emissor CPA em uso | Nenhum ficheiro que a reversão apague pode estar em `mesh/cpa.json`, em `pools` de `integrations/config.json` ou em `config.json` do emissor. Um caminho por `current` só passa se o ficheiro existir na versão anterior e respeitar o SHA-256 fixado. Um destes ficheiros ilegível também bloqueia | Aponta-o para uma cópia fora de `versions/` |
| Turnos Codex | Ver abaixo | Espera ou cancela-os |

Os dois primeiros também se aplicam a `fleet_install.py rollback`.

## Turnos Codex em curso

O cliente de um turno Codex e o seu supervisor são processos destacados, mas ficam no cgroup do gestor. Ao parar o serviço, o systemd mata-os. O turno continuaria na cloud sem limite, cancelamento nem registo do resultado.

- `activate` e `rollback` recusam se houver um turno em curso, em Linux e no Mac, mesmo sem serviço instalado. A prova são os bloqueios dos registos em `~/.local/state/fleet/openai/cli`. O estado da operação não chega, porque pode terminar antes do turno.
- Ao instalar, reiniciar ou parar o serviço, seguram também o bloqueio do diário do adaptador OpenAI. Nenhum turno começa entre a verificação e a paragem.
- Um turno que comece a meio da ativação e antes de o serviço parar faz repor a versão anterior sem tocar no serviço. Se começar já com o serviço novo e a ativação falhar, a reversão para. Quando o turno terminar, usa `rollback --apply`.

Para terminar um turno usa `fleet job cancel-turn ID` e confirma a paragem.

Os registos ficam em `~/.local/opt/fleet/rollouts/`, com os programas usados, para a reversão não depender do pacote.

| Código | Significado |
| --- | --- |
| 0 | Concluído ou plano sem bloqueios |
| 2 | Recusado |
| 3 | Plano com bloqueios |
| 5 | Falhou, ou diagnóstico com divergências |

## Limites

- `rehearse` não cobre o serviço, os plugins nativos nem o Agent Home real. O ensaio RC57 cobre-os com `systemd` real isolado em Linux e com um supervisor de laboratório no Mac. A RC60 acrescenta a ativação com um serviço já limitado e vigiado.
- O Codex fixa a pasta da versão. Uma instalação feita só com `fleet_install.py` deixa-o na versão anterior até à ativação seguinte. O diagnóstico assinala-o.
- Os plugins são instalados e retirados pelas CLIs dos clientes, que reescrevem a própria configuração. Um plugin desativado fica como está.
- As [ligações persistentes da malha](mesh.md#ligação-persistente-entre-máquinas) usam uma cópia própria do programa e continuam a ser revistas à parte.
- A verificação dos comandos da skill confirma o comando e, nos grupos conhecidos, o subcomando. Não confirma as opções nem os argumentos.
- O relatório do ensaio não é assinado. Guarda-o em privado.
- O utilitário `fleet_service.py` desta versão verifica também o diário local antes de parar ou substituir o serviço. Uma chamada direta ao `systemctl`, uma falha abrupta ou uma versão antiga podem matar o supervisor. Um turno enviado pelo Chrome não tem processo local e não é detetado. Os supervisores de `fleet-thread` e `fleet-compute` lançados pelo gestor nesta máquina também não, embora `activate` recuse com esses trabalhos em curso.
- Enquanto o serviço reinicia, um pedido Codex novo espera pelo diário. Se a espera passar de 90 segundos, responde `journal_busy` sem enviar nada.
- O emissor só é encontrado em `~/.config/fleet/issuer`, na pasta indicada em `mesh/cpa.json` ou, na malha e no verificador, nas pastas das variáveis `FLEET_MESH_HOME`, `XDG_CONFIG_HOME` e `FLEET_INTEGRATIONS_HOME` de quem reverte. Uma unidade ou um programa do operador com caminhos próprios não é visto.
- `stateSchema` é uma declaração confirmada nas fontes Go durante a compilação oficial. `fleet_install.py bundle` não a confirma. Instalar um pacote mais antigo por cima, em vez de reverter, não passa por esta verificação.
- Ao ativar a partir de um pacote sem `stateSchema` com a base já no formato 9 ou superior, não há regresso automático: uma ativação falhada também para na reversão. Confirma o formato com `fleet_install.py snapshot` antes de aplicar.
- `fleet_install.py rollback --force` ignora os bloqueios da base e do emissor.

## Testes

```sh
cd scripts/install && python3 -B -m unittest test_rollout test_machines
```
