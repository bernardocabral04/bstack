# Instalar o Fleet por utilizador

[Início](../README.md) · [Operação](operations.md) · [Compatibilidade](compatibility.md) · [Ativação e reversão](rollout.md)

A RC116 distinguiu as alterações do sinal de vida na Linux Box 2 e testou a troca da ligação entre executáveis com um gestor descartável no Mac. A cópia final depois da paragem tem de coincidir integralmente. O instalador diário ainda não incorpora o novo verificador.

Na RC115 passaram os dois restauros e os 45 passos de simulação. A comparação exata com o gestor da Linux Box 2 detetou a atualização do sinal de vida. A RC87.1 continua ativa. Os relatórios produzidos com a exceção de vagas não autorizam instalar a candidata.

A RC114 confirmou o fecho e a recolha da observação de 24 horas da RC87.1. As 1 440 leituras e as 96 verificações passaram. O verificador da RC109.1 confirmou o diário e os quatro relatórios. Para preparar a atualização, confirmar a janela nas três máquinas e o restauro das cópias do Mac e da Linux Box 2.

Na RC113, a candidata RC109.1 passou os 15 passos na própria Linux Box 1. Estão confirmados os quatro relatórios de laboratório. Continuam por verificar o diário fechado da RC87.1, a janela nas três máquinas e as cópias restauráveis antes de rever uma ativação.

O verificador da RC112 confere os quatro pacotes, as fontes da RC109.1 e os relatórios dos destinos. Exige o diário fechado da RC87.1, incluindo a confirmação da recolha e as 96 verificações. Ignora as aprovações da RC95.1. A conclusão do verificador permite rever as provas. A ativação continua a exigir um plano próprio e uma janela livre.

Na RC111, a candidata RC109.1 passou o ensaio de atualização e reversão no Mac e na Linux Box 2. A verificação da variante de executora na Linux Box 2 é independente da prova exigida na Linux Box 1. O verificador devolve código 3 enquanto faltar um relatório do destino. Os verificadores antigos continuam vinculados à RC95.1.

Na RC110, a candidata RC109.1 em Linux restaurou uma cópia da fila no formato 16. A consulta do pedido coincidiu com o original. Só o gestor da fila original executou o projeto. Após o fecho, a reversão para a RC87.1 preservou a consulta do resultado. O ensaio usou um fornecedor simulado e não valida a recuperação das configurações de uma máquina real.

A RC109.1 impede a reversão para a RC87.1 enquanto a fila de projetos exige formato 16 ou a política contém `cloudPool.useWarmProjects`. Conclui o trabalho e confirma que a versão anterior suporta a base e a política resultantes. A prova usou instalações descartáveis em macOS e Linux. A versão diária continua na RC87.1.

O verificador da RC105 compara o resultado efetivo de cada alteração com os planos, os registos e o destino de reversão antes de prosseguir para outra máquina. A verificação foi testada com dados simulados. A RC87.1 continua ativa.

A verificação final da RC104 repete a leitura dos três planos e a admissão nas três máquinas antes de considerar a primeira mudança. Qualquer trabalho, alteração da prova ou divergência de identidade impede o avanço. A observação de 24 horas ainda está em curso.

O comparador da RC103 verifica se os três planos finais mantêm a sequência de passos dos ensaios. A revisão vale cinco minutos nesta prova. Uma divergência exige nova análise antes da primeira alteração. A comparação passou com dados sintéticos e aguarda o fim da observação real.

A consulta da RC102 verifica a fase da observação e a disponibilidade dos três computadores sem ocupar vagas. Distingue a recolha única da RC96 da revisão da RC100. Não ativa a candidata.

A RC101 confirmou o papel da Linux Box 1 e testou duas reversões numa executora isolada na Linux Box 2, incluindo uma interrupção após instalar a candidata. A revisão do lote exige uma janela sem trabalhos em curso e uma leitura nova após a observação diária.

A verificação da RC100 distingue a Linux Box 1, executora sem base do gestor, das duas máquinas que exigem cópia restaurável. Se uma atualização parar, conferir os diagnósticos e as transações do lote antes de decidir a próxima reversão.

O plano da RC99 confere que o dia foi recolhido e que os três novos ensaios e as cópias restauráveis são posteriores ao fecho. A consulta não ativa a candidata. A margem de 30 minutos para os ensaios e cópias é uma escolha conservadora do laboratório.

A consulta conjunta da RC98 verifica o fecho da observação, os relatórios, as fontes e a disponibilidade das três máquinas na mesma ronda. Um resultado positivo permite repetir os ensaios de atualização. O instalador e a verificação de cópias continuam obrigatórios antes da mudança.

Antes de trocar a versão diária, usar a verificação local da RC97 em cada destino. Exigir ausência de trabalho pendente e confirmar que o restauro da cópia privada coincide com o estado ativo. A consulta sem cópia é apenas informativa.

O verificador da RC96 confirmou as fontes e os três relatórios. A observação da RC87.1 ainda está em curso. Esperar pela unidade inativa e pelo fecho antes da recolha única. Não ativar a candidata apenas com os relatórios das máquinas.

A RC95.1 passou os 15 passos de atualização e reversão em cada máquina. O verificador exige o manifesto aprovado, fontes sem divergências, três relatórios próprios e a prova completa de 24 horas da RC87.1 na Linux Box 2. A versão diária continua na RC87.1.

O plano da RC94 exige um relatório por máquina. A recompilação da RC93.1 coincidiu com a original. Faltam o ensaio na Linux Box 1 e a conclusão da observação diária antes da mudança de versão.

A candidata RC93.1 passou o ensaio de atualização, cópia, restauro e reversão a partir da RC87.1 em instalações descartáveis no Mac e na Linux Box 2. A versão diária permanece inalterada.

O RC56 inclui a skill `fleet:manage` e os manifestos locais para Claude e Codex. Empacotar a skill não a ativa. O [ensaio de atualização](rollout.md) verifica o par de versões antes de ativar o plugin. As [reservas de migração](migration-reservations.md) e a autorização de envio pelo gestor exigem versões compatíveis da base.

O [instalador](../scripts/install/fleet_install.py) cria um pacote verificável com a CLI e os adaptadores e instala-o numa pasta privada do utilizador, em Linux ou macOS. Cada versão fica numa pasta própria. Sem `--apply`, os comandos só mostram o plano. A aplicação fica registada e pode ser revertida.

Requer Python 3.9 ou posterior, só com a biblioteca padrão. Não usa a rede, `sudo`, credenciais nem contas. Não ativa serviços.

## Cópia e restauro isolado

A candidata RC93.1 inclui a skill `fleet:manage` independente das regras pessoais, o [auxiliar de cópia](../scripts/backup_state.py) e o leitor SQLite da própria CLI. Na versão instalada, usa `~/.local/opt/fleet/current/scripts/backup_state.py` no [procedimento de cópia](operations.md#cópia-do-gestor). Confirma primeiro a versão e a presença do auxiliar. A instalação diária RC87.1 ainda não o inclui. A atualização não cria cópias automáticas nem altera o gestor.

## Controlador de provisionamento

A distribuição RC35 inclui [o comando de provisionamento](cloud-bootstrap.md), os módulos Python, os perfis e o código enviado à VM. Este comando exige Python 3.11 ou posterior. O manifesto do operador fixa a árvore instalada completa, incluindo o executável. Se faltar algum ficheiro, se a política apontar para outra instalação ou se existir código extra não autorizado, a CLI recusa iniciar o controlador. Instalar o pacote não ativa a rede, o Chrome ou o CPA.

## Ferramentas de laboratório

O pacote candidato da RC64 inclui a preparação dos clientes e o lançador de disponibilidade. Estas ferramentas ainda não fazem parte da versão diária RC60.2. Usa Python 3.11 ou posterior e o caminho da versão candidata verificada. As consultas seguintes não enviam trabalho.

```sh
export FLEET_LAB_ADAPTERS="$raiz/adapters"
python3 -IB "$raiz/scripts/clients/lab.py" survey
python3 -IB "$raiz/scripts/clients/lab.py" capacity anthropic
python3 -IB "$raiz/tests/cloud/rc61/dispatch.py" status "$canal_openai"
```

O lançador importa o plano e o adaptador do próprio pacote. As configurações privadas e a reserva do operador ficam fora da versão. Uma atualização ou reversão na mesma conta local preserva a reserva. Com `reconcile_only`, consulta o resultado original. Um cliente em `completed` pode ter terminado sem executar qualquer comando na VM, como na RC63.

## Ordem de atualização no RC27

Antes de ativar `receipt-v1`, instala e verifica a nova versão em cada gestor, reserva e executor. Confirma o leitor numa cópia isolada e preserva uma cópia consistente do estado anterior. O teste de compatibilidade mostrou que a CLI RC21 recusa a base replicada depois do primeiro recibo vinculado. A reversão dos ficheiros não converte a base. Restaurar um estado anterior exige reconciliar os efeitos posteriores antes de libertar a fila.

## Verificar se a versão está pronta

Antes de compilar, corre `check` na raiz do Fleet. Só lê o checkout e a lista de fontes do Go. Não precisa de os ficheiros estarem no Git.

```sh
b=scripts/install/build_release.py
python3 -IB "$b" check
python3 -IB "$b" diff --sources ~/.local/state/fleet/releases/0.2.0-rc33.3/sources.json
```

`check` lista de uma vez os componentes, módulos e auxiliares em falta, o código de `adapters/` por classificar e os imports que ficariam fora do pacote. Indica também quantos ficheiros da versão estão alterados, por acrescentar ou escondidos pelo `.gitignore`. Termina com 5 se faltar algum ou se o checkout mudar durante a leitura. Os ficheiros fora do Git dão um aviso, porque um clone do commit não reproduz a versão. Com `--committed` passam a problema. Usa esta opção num clone limpo antes da versão final.

Os avisos «refere» e «fica de fora» apontam código que o pacote não leva. Decide em cada caso se falta em `CONTROLLER` ou `HELPERS`. A deteção lê imports e caminhos escritos por extenso. Não segue caminhos montados em execução.

`diff` compara a versão instalada nesta máquina com o checkout: ficheiros, adaptadores cujo digest muda na política e, com o `sources.json` da versão instalada, as fontes Go. Assinala também ficheiros instalados que tenham sido alterados. Não altera a instalação. Para comparar dois pacotes, por exemplo os de Linux a partir do Mac, usa `--from`, `--from-sha256`, `--to` e `--to-sha256`. Termina com 5 se houver diferenças.

Os dois aceitam `--json`. A saída tem nomes de ficheiros do Fleet, resumos e contagens. Substitui o caminho do HOME por `~` e não inclui conteúdos, inventário ou variáveis de ambiente. Uma recusa devolve `kind: fleet-refused` e o código 2.

## Criar o pacote

Na raiz do Fleet, com o Go 1.26.6 e os módulos já em cache, o [construtor](../scripts/install/build_release.py) prepara tudo numa pasta nova fora do checkout. Não instala nem contacta máquinas.

```sh
umask 077
unset CPA_POOL_KEY
v=0.2.0-rc35.1
out="$HOME/.fleet-$v"
python3 -IB scripts/install/build_release.py build "$out" --version "$v" --rebuild
(cd "$out" && shasum -a 256 -c SHA256SUMS)
```

1. Copia para `src/` as fontes Go dos dois destinos, os adaptadores e as ferramentas. Recusa se o checkout mudar durante a cópia ou se faltar um componente. `sources.json` regista o SHA-256 de cada ficheiro.
2. Compila `darwin/arm64` e `linux/amd64` a partir dessa cópia, sem rede, e cria um pacote por destino. As flags são as das [imagens cloud](../scripts/images/README.md), por isso o executável Linux coincide byte a byte com o das imagens.
3. Com `--rebuild`, repete a compilação e os pacotes noutra pasta com a cache vazia. Recusa se um byte diferir.
4. Gera as imagens em `images/` e compila-as a partir do próprio script. `--no-images` dispensa este passo.
5. Cria `fleet-VERSÃO-release.json` e `SHA256SUMS`.

`--jobs` limita as compilações Go em paralelo, 3 por omissão. Se o passo offline falhar por falta de módulos, corre uma vez `GOTOOLCHAIN=go1.26.6 go mod download`. Uma falha deixa a pasta por concluir, sem `SHA256SUMS`. Repete com uma pasta nova.

Para saber se o checkout ainda corresponde a uma versão, incluindo os adaptadores, usa `drift`. Termina com 5 e lista os ficheiros se houver diferenças.

```sh
python3 -IB scripts/install/build_release.py drift "$out/sources.json"
```

O construtor usa `fleet_install.py bundle` e `release`, que também podem ser chamados à mão. O `bundle` escreve `fleet-VERSÃO-SO-ARQ.tar.gz` e o ficheiro `.sha256` e mostra o resumo. O empacotamento usa gzip de nível 6 com data fixa. Para comparar os resumos, usar o mesmo binário, versão, instalador e ficheiros de origem. Além da CLI e dos utilitários de `libexec`, entram os adaptadores de `LAYOUT` e os ficheiros de provisionamento de `CONTROLLER`. Estes incluem o par da VM e o módulo de rede de `tests/cloud/rc32/cloud/`. Ficam de fora `hosts.json`, `cloud-standby.json`, políticas privadas, suites de testes, caches e o código listado em `EXCLUDED`, hoje `adapters/standby/standby.py`. Qualquer outro executável, `.py` ou `.sh` em `adapters/` faz o comando recusar até constar de uma das listas. O comando recusa um executável Mach-O ou ELF de outro destino e um pacote que já exista.

| Componente | Ficheiros | Digest fixado na política |
| --- | --- | --- |
| CLI | `bin/fleet`, `libexec/fleet_install.py`, `libexec/fleet_service.py`, `libexec/fleet_mesh_link.py` e `libexec/fleet_bun.py` | — |
| Provisionamento | Controladores, auxiliares, perfis, par da VM e `adapters/lab/fleet-lab` | SHA-256 do manifesto em `package.manifestSha256` |
| `host` | `fleet-host`, `fleet_host.py`, `probe.sh`, `hosts.example.json` | executável, `fleet_host.py`, `probe.sh` |
| `anthropic`, `openai` | executável e módulos do pacote | executável e `*.py` do pacote, por nome |
| `mesh` | `fleet-mesh` | ficheiro |
| `inference` | `coordinator.py`, `fleet_acp.py`, `mailbox.py` | — |
| `compute` (opcional) | `fleet-compute`, `fleet_compute.py`, `agent.py` | executável, `fleet_compute.py`, `agent.py`, por esta ordem |
| `integrations`, `issuer`, `thread` (opcionais) | `fleet-integrations`, `fleet-issuer`, `fleet-thread` | ficheiro |
| `cloud-standby` (opcional) | `provision`, `guest`, `copy` e o pacote `fleet_cloud_standby` | cada entrada como ficheiro. O pacote tem digest próprio |

Um componente opcional só entra se existir algum dos seus executáveis e, nesse caso, tem de estar completo. `bundle` aceita um checkout sem eles. O construtor exige todos. O `manifest.json` regista o SHA-256 de cada ficheiro, a chave de cada adaptador (`compute`, `cloud-standby/provision`, …), os componentes incluídos e o digest próprio de `fleet_cloud_standby`. O executor nativo de `executor/` é compilado dentro de `bin/fleet` e não acrescenta ficheiros ao pacote.

Transmite o resumo por um canal separado do pacote. É ele que autoriza a instalação.

## Versão comum

`release` junta os pacotes de uma versão e, opcionalmente, o manifesto das imagens cloud num único manifesto. O construtor já o corre. Lê cada pacote com o `.sha256` ao lado e valida-o como na instalação.

Sem `--images`, passa o perfil com `--profile sha256:…`, o `digest` de `fleet profile show default --json`. O comando recusa:

- versões diferentes ou dois pacotes para o mesmo destino;
- pacotes com adaptadores, pacotes Python ou o próprio instalador diferentes. Só `bin/fleet` pode variar entre destinos;
- um `images.json` de outra versão ou com outro perfil;
- imagens cujo executável difere do pacote `linux-amd64`. `--allow-image-binary-diff` aceita-o e regista um aviso.

O manifesto regista os componentes, o resumo de `sources.json` e, por destino, o resumo do pacote, do `manifest.json` e de `bin/fleet`, e ainda o executável, as fontes e os scripts das imagens. Mostra o próprio SHA-256 na última linha. Transmite-o em separado, como o dos pacotes.

## Planear e aplicar

```sh
umask 077
python3 -IB fleet_install.py install fleet-0.2.0-rc33-linux-amd64.tar.gz --sha256 RESUMO
python3 -IB fleet_install.py install fleet-0.2.0-rc33-linux-amd64.tar.gz --sha256 RESUMO --apply
```

O primeiro comando valida tudo e mostra o plano, o tipo de mudança, os digests a fixar na política e os bloqueios. Não cria pastas. O segundo aplica o mesmo plano. Termina com 2 se recusar, 3 se o plano tiver bloqueios, 4 perante um conflito na reversão e 5 se `verify` encontrar divergências.

A linha `mudança` distingue a primeira instalação, a atualização, a reativação de uma versão já extraída, por exemplo para voltar à anterior sem reverter, e a versão já ativa. Na reativação, o instalador confirma primeiro que a pasta coincide com o manifest registado, sem ficheiros alterados, a mais ou com outras permissões. Se não coincidir, bloqueia.

A validação exige o SHA-256 exato do pacote. Recusa entradas absolutas, com `..`, ligações, dispositivos, ficheiros repetidos ou fora do manifest e um pacote de outro sistema ou arquitetura. Confirma ainda que cada adaptador tem os ficheiros abrangidos pelo digest e recalcula o digest próprio dos pacotes. Depois de extrair, confirma cada ficheiro e corre `bin/fleet adapter digest` em cada adaptador. O resultado tem de coincidir com o cálculo do instalador. Um executável que não arranque nesta máquina ou que use regras de digest anteriores aos adaptadores incluídos bloqueia a instalação.

| Caminho | Conteúdo |
| --- | --- |
| `~/.local/opt/fleet/versions/VERSÃO-SO-ARQ/` | Versão extraída, pastas 0700, executáveis 0500, restantes ficheiros 0400 |
| `~/.local/opt/fleet/current` | Ligação para a versão ativa, trocada de forma atómica no último passo |
| `~/.local/opt/fleet/transactions/ID/` | Diário e cópias anteriores dos ficheiros substituídos |
| `~/.local/opt/fleet/state.json` | Versões instaladas, transações por reverter e ficheiros geridos |

`--prefix` aceita outra pasta dentro do HOME. Os caminhos só podem ter letras, algarismos e os caracteres `.`, `_`, `/`, `@`, `+` e `-`. Um bloqueio impede duas instalações simultâneas no mesmo prefixo.

### Opções

| Opção | Efeito |
| --- | --- |
| `--launcher` | Cria `~/.local/bin/fleet` como ligação para `current/bin/fleet`. Recusa um ficheiro ou ligação alheios. |
| `--agent-home` | Escreve `~/.config/fleet/agent-home.env` com `AGENT_HOME_FLEET_CLI` a apontar para `current/bin/fleet`. |
| `--service` | Escreve a unidade de utilizador systemd ou o LaunchAgent. Não a carrega nem a ativa. |
| `--pin-policy` | Atualiza `path` e `sha256` das entradas da política que já apontavam para uma versão instalada. |

As ligações, a ponte e a unidade apontam para `current`. Basta pedi-las uma vez. As atualizações seguintes só trocam a versão.

## Ensaiar a atualização e a reversão

Com o pacote em uso e o candidato para o sistema desta máquina, o [ensaio](../scripts/install/rehearse.py) corre num HOME temporário, com os executáveis e o instalador dos pacotes.

```sh
python3 -IB scripts/install/rehearse.py \
  --from ~/.local/state/fleet/releases/0.2.0-rc33.3/darwin-arm64/fleet-0.2.0-rc33.3-darwin-arm64.tar.gz \
  --to "$out/darwin-arm64/fleet-$v-darwin-arm64.tar.gz"
```

Cria inventário, pools, política, operações simuladas e uma máquina retirada com a versão em uso. Depois planeia, interrompe a atualização logo após a troca de `current` e recupera. Atualiza, abre os auxiliares e lê o estado antigo. Reverte antes de usar a candidata e volta a reverter depois de criar trabalho e retirar outra máquina. Em cada passo compara os ficheiros privados e pede à versão ativa que leia as operações. Para no primeiro passo que falhar e termina com 5. `--json` devolve os passos e os tempos sem caminhos nem nomes da máquina.

Corre-o também numa Linux Box com o pacote `linux-amd64`. Um resultado no Mac não valida o executável Linux.

## Atualizar as três máquinas

Usa a mesma pasta `$out` nas três. O Mac recebe `darwin-arm64` e as duas Linux Boxes `linux-amd64`. Corre primeiro sem `--apply` em cada uma e revê o plano. O inventário, `machine-pools.json` e os trabalhos ativos ficam como estão. Atualiza primeiro os destinos dos pools e só depois o Mac.

```sh
d() { cut -d' ' -f1 "$out/$1/fleet-$v-$1.tar.gz.sha256"; }
r=$(shasum -a 256 "$out/fleet-$v-release.json" | cut -d' ' -f1)
for h in linux-box-1 linux-box-2; do
  ssh "$h" "umask 077; mkdir -p ~/.local/state/fleet/releases/$v"
  scp "$out/linux-amd64/fleet-$v-linux-amd64.tar.gz" scripts/install/fleet_install.py "$h:.local/state/fleet/releases/$v/"
  ssh "$h" "cd ~/.local/state/fleet/releases/$v && python3 -IB fleet_install.py install fleet-$v-linux-amd64.tar.gz --sha256 $(d linux-amd64) --launcher --pin-policy"
done
python3 -IB "$out/src/scripts/install/fleet_install.py" install "$out/darwin-arm64/fleet-$v-darwin-arm64.tar.gz" --sha256 "$(d darwin-arm64)" --launcher --pin-policy
```

Repete cada `install` com `--apply` e segue para a [comparação entre máquinas](#comparar-máquinas-e-imagens). `--launcher` é necessário em todas, porque os pedidos remotos de [machine pools](machine-pools.md) chamam `~/.local/bin/fleet`. `--pin-policy` não faz nada sem `policy.json`.

### Confirmar que nada se perdeu

`snapshot` resume o inventário, a configuração, as operações, os trabalhos, as gerações retiradas, os bilhetes do árbitro e os recibos. `preserved` compara dois resumos da mesma máquina. Tira o primeiro antes de `--apply`, sem trabalhos em curso, e repete depois da atualização e depois de uma eventual reversão.

```sh
s=$(mktemp -d)
i=scripts/install/fleet_install.py
for h in linux-box-1 linux-box-2; do ssh "$h" 'python3 -IB - snapshot --json' <"$i" >"$s/$h-antes.json"; done
# atualizar ou reverter
for h in linux-box-1 linux-box-2; do
  ssh "$h" 'python3 -IB - snapshot --json' <"$i" >"$s/$h-depois.json"
  python3 -IB "$i" preserved "$s/$h-antes.json" "$s/$h-depois.json"
done
```

No Mac corre `python3 -IB "$i" snapshot --json` diretamente. `preserved` termina com 5 se um registo desaparecer, mudar de intenção ou sair de um estado final, se uma geração recuar, se uma máquina retirada voltar a estar ativa ou se o inventário, os pools ou a política mudarem além dos pins geridos. Aceita operações novas e as que avançaram entretanto. Um estado ilegível conta como problema.

O aviso sobre o formato da base significa que a versão nova já gravou um formato que a anterior pode recusar. Nesse caso não revertas sem ensaiar primeiro. Não restaures uma cópia antiga da base para contornar o aviso, porque repõe autorizações já revogadas.

Antes da reversão, o instalador compara os formatos das bases local e de simulação com a declaração do pacote anterior. Bloqueia formatos desconhecidos, versões sem capacidade de leitura e a ausência do árbitro exigido a partir do formato 7. Desde a RC109.1, nem `--force` permite reverter para um executável incompatível com a base. Continua a ser necessário ensaiar a leitura de uma cópia com a versão de destino.

As ferramentas de preparação de imagens e o ensaio de atualização ficam no conjunto de fontes congeladas. A presença de `with_channel.py` no manifesto de fontes não ativa um canal nem instala uma imagem nos fornecedores.

Os resumos não têm nomes, IDs ou endereços. As etiquetas são SHA-256 truncados e um nome conhecido pode ser confirmado por tentativa. Guarda os ficheiros em privado.

## Configuração privada e política

O instalador pode ler a configuração para verificar a compatibilidade. Para gerir ficheiros em `~/.config/fleet` na instalação, usa `--agent-home` ou `--pin-policy`. Mesmo com estas opções, só altera `agent-home.env` e os pares `path`/`sha256` de `policy.json`. `hosts.json`, os ficheiros dos adaptadores e as restantes chaves da política ficam intactos.

O Fleet só aceita adaptadores com caminho real sem ligações. Por isso a política fixa a pasta da versão e não `current`. Na primeira instalação, revê os valores `pin` do plano e acrescenta-os manualmente à política, como descrito em [Política para operações reais](operations.md#política-para-operações-reais). O instalador nunca aprova adaptadores, perfis, custos ou identidades.

As entradas de `cloud-standby` verificam o pacote contra o campo `package` de `~/.config/fleet/cloud-standby.json` ou `cloud-standby-guest.json`. O instalador mostra esse valor em `pacote` no plano e em `status`. Com `--pin-policy`, lê só esse campo e avisa se for diferente. Nunca o altera. Atualiza-o depois de aplicar, ou o standby recusa arrancar. Repõe o valor anterior se reverteres.

Numa atualização com `--pin-policy`, cada objeto com `path` dentro de `versions/` passa para o mesmo ficheiro da nova versão, com o digest calculado sobre os ficheiros instalados. Inclui objetos aninhados, como `protection` e `protection.next`. Os caminhos fora do prefixo ficam como estão. Uma entrada cujo ficheiro desapareceu bloqueia o plano. A política tem de ser um ficheiro 0600 do utilizador, sem ligações, com até 256 KiB e sem chaves repetidas. Mantém-se 0600 e a versão anterior fica na transação. A opção transfere para o resumo do pacote a aprovação dada à versão anterior. Usa-a só com um pacote revisto.

## Confirmar a versão efetiva

```sh
python3 -IB fleet_install.py verify --version 0.2.0-rc33 --release fleet-0.2.0-rc33-release.json --release-sha256 RESUMO
```

`verify` não escreve nada. Confirma que:

- `current` aponta para uma versão gerida e registada, sem transações pendentes nem `service.hold`;
- o `manifest.json` é o registado na instalação e cada ficheiro tem o digest e as permissões do manifest, sem ficheiros a mais;
- o sistema e a arquitetura são os desta máquina e, com `--version`, a versão é a esperada;
- com `--release`, o resumo do pacote, do manifest e de `bin/fleet` coincide com a entrada deste destino;
- `bin/fleet profile show default --json` responde num HOME vazio com o perfil do manifesto. Só executa `bin/fleet` se o digest coincidir. `--no-run` dispensa este passo.

Avisa se `~/.local/bin/fleet` ou o `fleet` do PATH não forem a versão ativa, se um processo ainda usar outra versão instalada e se a guarda de arranques estiver ativa. Mostra o SHA-256 de `machine-pools.json`, sem o conteúdo. `--json` devolve tudo, incluindo `problems` e `warnings`.

### Comparar máquinas e imagens

`verify` só vê a máquina onde corre. `compare` junta os resultados e assinala qualquer divergência com o manifesto: versão, pacote, executável, perfil, ligação `~/.local/bin/fleet`, processos com a versão anterior e `machine-pools.json` diferente. Termina com 5 se houver divergências ou se faltar uma máquina de `--expect`. O instalador entra por stdin, por isso também funciona antes da atualização e não escreve nada.

```sh
t=$(mktemp -d)
i="$out/src/scripts/install/fleet_install.py"
python3 -IB "$i" verify --json >"$t/macbook.json"
for h in linux-box-1 linux-box-2; do ssh "$h" 'python3 -IB - verify --json' <"$i" >"$t/$h.json"; done
python3 -IB "$i" compare --release "$out/fleet-$v-release.json" --release-sha256 "$r" \
  --expect macbook,linux-box-1,linux-box-2 \
  macbook="$t/macbook.json" linux-box-1="$t/linux-box-1.json" linux-box-2="$t/linux-box-2.json"
```

Para cada imagem cloud acrescenta `--image NOME=FICHEIRO` com o resultado da [verificação da sessão](../scripts/images/README.md#verificação-numa-tarefa-nova).

## Reverter

```sh
python3 -IB fleet_install.py rollback
python3 -IB fleet_install.py rollback --apply
```

`rollback` desfaz a última transação: repõe `current`, as ligações, a política e os ficheiros anteriores, apaga os ficheiros e pastas criados e remove a versão que essa transação extraiu. Repetido, recua para a transação anterior. Se alteraste um ficheiro gerido depois da instalação, o plano assinala-o e `--apply` recusa. Também recusa apagar uma versão que `policy.json`, tal como ficará depois da reversão, ainda fixa. É o caso dos pins acrescentados à mão depois da primeira instalação. Muda primeiro a política ou reativa outra versão. O instalador verifica as chaves de topo e as chaves diretas de `cloudPool` na política que vai ficar ativa. Na RC109.1, `--force` pode repor ficheiros alterados depois da instalação, mas mantém os bloqueios por incompatibilidade de formato e por chaves desconhecidas da versão anterior. Verifica as referências aos ficheiros que seriam apagados antes de usar essa opção. Uma falha durante `--apply` reverte os passos já feitos antes de terminar.

Se o processo morrer a meio, a transação fica por concluir. A instalação seguinte é bloqueada até correres `rollback --apply`. O estado é visível em `status --json`, incluindo os digests da versão ativa e se os ficheiros geridos foram alterados.

## Serviço de utilizador

Para recuperar o gestor após uma falha, usa o [serviço persistente](service.md). A partir de RC33.3, verifica a instalação e consulta o plano sem precisar do checkout.

```sh
dir="$HOME/.local/opt/fleet/current/libexec"
python3 -IB "$dir/fleet_install.py" verify --json
python3 -IB "$dir/fleet_service.py" install --json
```

O plano exige uma política privada com `manager`. A atualização do pacote deixa o serviço desligado se ainda não estiver instalado.

### Ligação persistente em Linux

A RC34 inclui `libexec/fleet_mesh_link.py`. Instalar a CLI não cria vínculos nem ativa unidades. Segue a [preparação em cada máquina](mesh.md#ligação-persistente-entre-máquinas) antes da primeira ativação. Se a ligação já está instalada, a unidade usa uma cópia própria do programa. Depois de atualizar ou reverter o pacote, revê o plano de cada par e repete `install --apply` com a versão pretendida. Faz a atualização de um lado de cada vez e confirma a ligação antes de passar ao outro.

### Unidade simples de versões anteriores

A opção `--service` do instalador escreve uma das unidades abaixo. Não combines esta opção com o serviço persistente.

| Sistema | Ficheiro | Ativação manual |
| --- | --- | --- |
| Linux | `~/.config/systemd/user/fleet.service` ou `$XDG_CONFIG_HOME/systemd/user/` | `systemctl --user daemon-reload` e `systemctl --user enable --now fleet.service` |
| macOS | `~/Library/LaunchAgents/local.fleet.daemon.plist` | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.fleet.daemon.plist` |

A unidade executa `current/libexec/fleet_install.py service-run`, que arranca `fleet daemon start` com umask 077. Proteções do reinício:

- Durante `install --apply` ou `rollback --apply`, `service.hold` adia o arranque com o código 75. O supervisor tenta de novo 30 segundos depois. Se o instalador morrer, o bloqueio mantém-se até `rollback --apply`.
- Mais de cinco arranques em 600 segundos criam `service.tripped` e terminam com 0, para o supervisor desistir. O mesmo acontece se `bin/fleet` não coincidir com o manifest. `service-reset` retira o bloqueio.
- O systemd usa também `Restart=on-failure`, `RestartSec=30`, `StartLimitBurst=5` e `UMask=0077`. O launchd usa `KeepAlive` só para saídas com erro e `ThrottleInterval` de 30 segundos.

Uma atualização não reinicia o daemon. O processo continua com a versão antiga até ao próximo arranque.

## Ponte Agent Home

`--agent-home` cria um ficheiro para carregar na shell ou no ambiente do Agent Home.

```sh
. "$HOME/.config/fleet/agent-home.env"
```

Com a variável definida, `agent-home fleet list`, `inspect` e `route` passam para a CLI instalada. O comportamento está descrito em [Compatibilidade](compatibility.md#do-agent-home-para-o-fleet). O instalador não edita o perfil da shell nem o Agent Home.

## Verificação

```sh
python3 -B -m unittest discover -s scripts/install -v
python3 -B -m unittest discover -s scripts/images -v
```

Os testes usam um HOME temporário, executáveis e um `go` sintéticos e nenhuma rede. Um deles confirma que todo o código de `adapters/` está classificado. Outro compara o digest dos adaptadores reais com `fleet adapter digest` de `bin/fleet` ou de `FLEET_TEST_BIN`.

Para ensaiar a atualização e a reversão com os executáveis reais, passa o pacote novo e o da versão em uso:

```sh
python3 -B scripts/smoke_distribution.py "$out/darwin-arm64/fleet-$v-darwin-arm64.tar.gz" --from PACOTE_ANTERIOR
```

Corre também num HOME temporário e cobre a escolha de máquinas com os pools e a malha simulada. Instala a versão anterior com inventário, pools e política, atualiza, usa os pools com o executável novo e reverte. Exige que o inventário e os pools fiquem byte a byte iguais, que a atualização só mude os pins geridos da política e que a reversão reponha tudo.

## Limites

- Não compila a CLI nem assina o pacote. A confiança vem do resumo transmitido em separado.
- Não apaga versões antigas automaticamente. Remove-as com `rollback` ou manualmente quando já não forem `current` nem estiverem fixadas na política.
- As unidades guardam o caminho absoluto do Python usado na instalação. Se esse Python mudar, reinstala com `--service`.
- A guarda de arranques conta tentativas no prefixo. Não substitui a monitorização do daemon nem distingue falhas do Fleet de falhas do supervisor.
- A ativação real das unidades e a ponte com um Agent Home instalado não foram exercidas nos testes.
- A CLI não tem versão própria. A versão efetiva é a do manifest instalado e é confirmada pelo digest de `bin/fleet`. Um `fleet` copiado para fora do prefixo só se identifica pelo SHA-256.
- `compare` confia nos ficheiros recebidos. Não os autentica nem contacta as máquinas.
- `snapshot` não lê a base de operações noutra máquina, o estado privado da malha, as renovações CPA nem os registos do T3. Uma base com uma transação interrompida aparece como ilegível.
- O ensaio usa operações simuladas. Uma cópia desse histórico em `live` só confirma a leitura. Não exercita o serviço persistente, a réplica nem trabalhos com árbitro na política.
- A deteção de processos lê `/proc` em Linux e `lsof` no macOS. Só vê os processos do utilizador que correm a partir de `versions/`.
- A procura de etiquetas JSON no executável nativo não distingue chaves com o mesmo nome em objetos diferentes. O instalador verifica o formato declarado da base SQLite, mas só uma prova de leitura e execução confirma a compatibilidade efetiva.
- Os pacotes dependem da biblioteca zlib do Python que os cria. Cria os dois na mesma máquina e distribui os ficheiros, sem os regenerar no destino.
- As fontes já não cabem no script das imagens. A partir da RC57, o [ficheiro privado](image-channel.md#instalar-sem-variáveis-de-fontes) substitui as variáveis se a imagem admitir a sua entrega prévia. Ver os limites no [guia das imagens](../scripts/images/README.md).
