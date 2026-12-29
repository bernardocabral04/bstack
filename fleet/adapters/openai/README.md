# Adaptador OpenAI Codex Cloud

[Início](../../README.md) · [Arquitetura](../../docs/architecture.md)

**Primeiro ciclo real no ambiente predefinido.** `fleet-openai` cria uma tarefa Codex Cloud nova com a conta e o ambiente configurados, envia uma preparação fixa e lê o resultado. Só declara `verified` quando a identidade, o T3 e as ferramentas exigidas ficam comprovados. O piloto usou seleção explícita do fornecedor.

O adaptador usa o fluxo dos ensaios P02. Abre uma tarefa nova a partir de `chatgpt.com` no perfil Chrome do operador, através do relay `mac-chrome`. Confirma a conta e o ambiente em **Location** antes de enviar e identifica a tarefa pelo UUID do endereço. Não usa API, credenciais ou segredos. Também não usa o ambiente, as ferramentas ou o estado do laboratório.

**Sem Chrome.** Um destino com `"client": "codex-cli"` e sem `toolEnvironment` usa `codex exec --cloud --env` e a retoma oficial. É uma opção por destino, com ambiente, conta e versão da CLI fixados. Com `user` e `codex.home`, usa um login separado do diário e confirma de quem é antes de cada envio. O contrato, as respostas próprias e os limites estão em [Codex Cloud pela CLI oficial](../../docs/openai-cli.md).

**CLI com confirmação no Chrome.** O percurso híbrido da RC95 é opcional e exige `fleet-openai`. A CLI faz o único envio. O [observador](fleet_openai/toolproof.py) cruza o diário com a saída de **Ran command** durante a recolha, verificação e arquivo de `git-roundtrip-v1`. O executável `fleet-openai-cli` continua estritamente sem browser e recusa esta configuração.

## Contrato

O adaptador lê um único pedido JSON em stdin e escreve um único documento JSON em stdout. O progresso sanitizado vai para stderr. O código de saída é `0` sempre que é emitido um documento. Um código diferente indica falha do próprio processo.

```json
{"version":1,"action":"create","requestId":"op-184","name":"worker-07","generation":1,
 "provider":"openai","target":"dev","externalId":"","environmentId":"","port":18900,
 "profile":{"tools":{"git":"required"},"agents":{"claude":"required"},"server":"optional",
            "agentHomeSync":false,"transport":"tailscale","os":"linux"}}
```

```json
{"version":1,"status":"ok","externalId":"0f8fad5b-d9cb-469f-a165-70867728950e"}
```

- `externalId` é o UUID da tarefa Codex. É estável e opaco, sem URL nem autenticação.
- `environmentId` é o ID do ambiente T3 lido na VM, em `userdata/environment-id`.
- `bootId` é o SHA-256 de `/proc/sys/kernel/random/boot_id`.
- `target` escolhe um destino da configuração privada. Se estiver vazio, usa `defaultTarget`.
- Pedidos com campos desconhecidos, outro `provider` ou valores fora do formato devolvem `failed` com o motivo. O perfil só escolhe nomes de listas fixas. Nenhum texto do perfil chega ao shell.

| Ação | Efeito | Resultado |
| --- | --- | --- |
| `preflight` | Sem browser nem escrita. Valida o perfil, a compatibilidade com o turno, a configuração, o destino e a porta | `ok preflight_ready`, `blocked` com o motivo de `create`, ou `failed generation_exists` |
| `create` | Regista a intenção, envia uma vez a preparação e confirma o UUID | `ok` com `externalId`. Antes do envio, `blocked` permite repetir. Depois do clique sem UUID, devolve `uncertain` e não reenvia. |
| `create` com `externalId` | Reconcilia um envio incerto. Só adota a tarefa se a página tiver o nonce deste pedido | `ok`, ou `failed reconcile_mismatch` |
| `lookup` | Lê só o diário local. Não usa o browser nem escreve | `ok created/prepared`, `uncertain`, `failed not_found` |
| `observe` | Lê a página da tarefa | `ok` com `turn_running`, `turn_idle`, `turn_finished` ou `prepared` |
| `bootstrap` | Espera até 150 s pelo resultado da preparação e regista-o. Não reenvia | `ok prepared`, `blocked turn_running`, `failed preparation_missing` |
| `verify` | Volta a ler a página e compara com o registo, o perfil e o `environmentId` pedido | `ok` com `verified:true`, ou o motivo do bloqueio |
| `recover` | Recuperação explícita do T3 na mesma tarefa com `preserveState` | `alive` ou `restarted` com a identidade original. Recusas explícitas na tabela [Recusas da recuperação](#recusas-da-recuperação). Nas tarefas efémeras continua a devolver `recover_unsupported`. |
| `check_recovery` | Reconciliação só de leitura | Usa a marca do seguimento anterior e nunca reenvia. |
| `wake` | Indisponível | `blocked wake_unsupported`. |
| `cancel` | Só no percurso da CLI oficial. Interrompe o turno através do cliente que o enviou | `ok cancelled` ou `turn_ended`, `uncertain cancel_unconfirmed`, `blocked cancel_unavailable`. No Chrome, `cancel_unsupported` |
| `capabilities` | Só no percurso da CLI oficial. Descreve o destino sem iniciar o cliente. Acrescenta `accountRef`, `projectRef` e `capabilities` à resposta | `ok`. No Chrome, `blocked capabilities_unsupported` |
| `destroy` | Com `archiveTask`, exige a tarefa original, o mesmo recibo, o fim do turno e o menu associado ao UUID exato. | `archived` ou, sem adesão, `blocked archive_manual`. A reserva fica em `cleanup_pending`. |
| `check_archive` | Relê a página original após um clique sem confirmação. Não repete o clique. Se o `destroy` perdeu a resposta durante a limpeza, lê só esse recibo. | `archived` com estado explícito e opção de desarquivar, ou `uncertain`. Depois de reconciliar a limpeza continua `uncertain`, porque o arquivo não foi clicado. Um novo `destroy` arquiva. |

## O que corre na VM

Por omissão o `create` envia um bloco Bash construído pelo adaptador. O bloco confirma com `command -v` as ferramentas e os agentes conhecidos do perfil: `git`, `gh`, `node`, `bun`, `docker`, `chromium`, `python`, `claude` e `codex`. Verifica a versão do T3 no caminho configurado e inicia `t3 serve` apenas em `127.0.0.1:<port>`. Depois de HTTP 200, lê o ID do ambiente e para o servidor. A tarefa devolve uma única linha:

```text
FLEET_PREP <nonce> <bootId> <uid> t3=<0|1> env=<environmentId|-> tools=<nome:0|1,...>
```

O analisador exige o nonce do pedido, valores concretos e o conjunto exato de ferramentas pedido. O texto do próprio pedido não satisfaz o formato. Duas linhas diferentes dão `failed ambiguous_result`. A linha é uma declaração da VM. A integridade depende de a página pertencer à tarefa criada. A OpenAI não fornece atestação.

## Configuração privada

O ficheiro é `~/.config/fleet/openai.json` ou `$XDG_CONFIG_HOME/fleet/openai.json`. `FLEET_OPENAI_CONFIG` aceita outro caminho no HOME. O adaptador recusa ficheiros dentro de um checkout Git, escrevíveis por outros ou de outro dono. Tem de existir um destino. Não há credenciais no ficheiro.

```json
{
  "version": 1,
  "operator": "Nome mostrado na conta ChatGPT",
  "chromeProfile": "Main",
  "mac": "mac",
  "chromeMcp": "~/.local/bin/mac-chrome-mcp",
  "defaultTarget": "dev",
  "targets": {
    "dev": {"environment": "nome do ambiente Codex", "t3Path": "/caminho/absoluto/t3", "t3Version": "0.1.16"}
  }
}
```

O campo opcional `modelLabel` na raiz fixa a etiqueta completa do modelo e do esforço, por exemplo `GPT-6.3 Astra Medium`. O adaptador exige cinco leituras estáveis, confirma o modelo já selecionado no menu e volta a validar a etiqueta imediatamente antes do envio. Uma divergência bloqueia o pedido. Não existe escolha de modelo alternativo.

Se a interface assinalar modelo indisponível e zero segundos de trabalho, sem resposta e com o desafio certo, o adaptador devolve `model_unavailable`. Uma tarefa nestas condições não produziu uma identidade T3. Com arquivo autorizado, o adaptador exige a mesma prova de rejeição ao abrir a tarefa e antes do clique. Uma página sem resultado não é suficiente.

Por omissão, o destino precisa de ter o T3 instalado e o arquivo é manual. Há três opções booleanas por destino, todas desligadas por omissão.

- `fetchT3` permite obter a versão 0.1.16 para Linux x64 a partir da publicação oficial por HTTPS quando falta o binário. Verifica o SHA-256 antes de extrair. A sonda corre sem privilégios numa pasta temporária. A linha de sucesso exige porta fechada e pasta removida no fim.
- `sampleHTTP` acrescenta dez sondas HTTP a intervalos de um segundo antes de parar o servidor. O recibo inclui `window=INÍCIO-FIM` em milissegundos Unix. Qualquer falha no processo ou no HTTP interrompe a prova. A CLI guarda os tempos no diário privado.
- `archiveTask` permite arquivar a tarefa concluída ao executar `destroy`. O adaptador regista a intenção antes do clique.

### Tarefa inicial `firstTask`

Opcional por destino e só no modo efémero. O único valor aceite é `"firstTask": "git-roundtrip-v1"`. Sem o campo, a preparação e o recibo ficam iguais. Outro valor ou `preserveState: true` dão `blocked config_invalid`.

Depois de o T3 responder e antes da limpeza verificada, a sonda sem privilégios cria `$base/first/repo` com `git init --template= --object-format=sha1`, sem hooks nem configuração do sistema ou global. Grava com `git hash-object -w --stdin` o conteúdo fixo `fleet git-roundtrip-v1 nonce=<nonce> name=<name> generation=<g>` seguido de uma quebra de linha. Lê o blob com `git cat-file blob`, compara-o byte a byte e confirma que `HEAD` não existe. A remoção de `$base` apaga o repositório. O recibo acrescenta:

```text
FLEET_PREP <nonce> <bootId> <uid> t3=1 env=<environmentId> tools=<...>[ window=...] task=git-roundtrip-v1:<blob>
```

O diário guarda `prep.firstTask = {"id": "git-roundtrip-v1", "blob": "<40 hex>"}`. O adaptador recalcula o SHA-1 Git do conteúdo a partir do nonce, do nome e da geração do registo, sem Git. `bootstrap` regista o recibo e depois valida-o. `verify` repete a validação. Sem recibo dá `failed first_task_missing`. Outro blob, outra tarefa ou outra identidade dão `failed first_task_mismatch`. Uma falha na VM dá `failed probe_git`, `probe_hooks`, `probe_roundtrip` ou `probe_commit`. Ligar ou desligar o campo depois do `create` dá `target_changed`. Uma tarefa com recibo divergente continua arquivável pelo `destroy`. O recibo continua a ser uma declaração da VM ligada ao nonce. Não é uma atestação.

### CLI Fleet pré-instalada

Com a imagem privada, o destino pode fixar a CLI com três chaves, todas ou nenhuma:

```json
"fleetPath": "/workspace/.lab-tools/bin/fleet",
"fleetSha256": "<SHA-256 do executável revisto em scripts/images/build.py>",
"fleetProfile": "sha256:<resumo do perfil default>"
```

A preparação confirma o SHA-256 do ficheiro antes de o executar. Depois corre uma vez `profile show default --json` num ambiente limpo e exige `version` 1, `status` `ok` e o resumo fixado, como o instalador da imagem. O recibo acrescenta `fleet:<0|1>` às ferramentas. Sem `fleet:1`, `verify` devolve `blocked fleet_cli_missing`. O registo guarda o pino no `create`. Um pino diferente na configuração dá `target_changed` e nunca envia nem adota. O caminho em `.lab-tools` é o da imagem. `t3-mesh` e `p02` continuam recusados. A verificação não comprova capacidades do gestor, adaptadores ou acesso a outras máquinas.

Para criar pelo Chrome, o ambiente deve estar selecionado em **Location** no perfil. Se não estiver, `create` devolve `blocked environment_not_selected` sem enviar nada. O adaptador recusa `codex-cloud-lifetime-lab` e caminhos do T3 com `.lab-tools`, `t3-mesh` ou `p02`.

O diário fica em `~/.local/state/fleet/openai/requests/`, com um ficheiro por `requestId` em modo 0600. A fase passa a `sending` antes do clique em **Send**. Um processo interrompido a partir daí nunca volta a enviar. Os pedidos que escrevem partilham um bloqueio. Um pedido que espere mais de 90 s devolve `blocked journal_busy` sem qualquer efeito e pode ser repetido.

## O que se sabe sobre recuperação

Os ensaios independentes de 18 e 19 de dezembro de 2026 usaram uma imagem de laboratório. No R1, a mesma tarefa voltou a servir HTTP 200 após mais de 45 minutos de repouso. O arranque Linux e os dois marcadores coincidiram. Cada fase usou uma pasta de estado T3 nova, pelo que o R1 não mediu a continuidade da conversa.

Em D1 e E1, cada servidor respondeu às 373 sondas HTTP durante 6 h 12 min entre a primeira e a última amostra, incluindo depois do fim do turno. Às 8 e 24 horas, respetivamente, os registos persistiam, o arranque tinha mudado e o processo já não respondia. Estes tempos não estabelecem um limite geral da plataforma.

Na prova de 20 de dezembro de 2026 no ambiente predefinido, o T3 0.1.16 recuperou o mesmo ambiente e projeto após duas interrupções com `SIGKILL`. O primeiro relançamento ocorreu no mesmo turno e o segundo no turno seguinte da mesma tarefa. A sonda reutilizou a pasta de estado, confirmou a ausência de HTTP antes de reiniciar e voltou a obter HTTP 200. A escrita sintética terminou com A, B e C uma vez cada. A sonda evitou a duplicação ao repetir os passos. O arranque Linux manteve-se e não havia conversas T3. A mudança de arranque continua fora do âmbito.

### Recuperação pela CLI

O RC4 recuperou uma função calculada pelo CPA Work fora da VM. O agente de teste reconheceu a instrução de continuação do T3 e reutilizou a resposta. O adaptador genérico não dispõe desse registo externo.

**O RC3 detetou uma repetição automática pelo T3.** A recuperação do servidor pode provocar uma nova chamada ao agente. Por omissão, se o processo desapareceu e a base de dados tem uma execução por resolver, a CLI devolve `blocked interrupted_run` antes de o relançar. Se a operação ficou bloqueada, consulta o diário e os efeitos externos. Só ativa `resumeInterrupted: true` no destino se o trabalho suportar repetição ou tiver uma proteção durável contra duplicações. Cancela a operação bloqueada com `bin/fleet operation cancel ID` e usa um novo identificador para essa decisão. Perante um resultado incerto usa apenas a reconciliação do pedido original.

Para uma tarefa nova, ativa `preserveState: true` e `archiveTask: true` no destino com T3 0.1.16, desativa `sampleHTTP` e acrescenta `recover` às capacidades autorizadas. Atualiza o SHA-256 do adaptador na política privada. O modo efémero continua a ser a predefinição. Não é possível converter tarefas já limpas.

```sh
bin/fleet create openai --name demo --file examples/pilot.yaml --profile openai-task --request-id demo-create
bin/fleet recover demo --generation 1 --request-id demo-recover --dry-run
bin/fleet recover demo --generation 1 --request-id demo-recover
bin/fleet destroy demo --generation 1 --request-id demo-destroy
```

A preparação cria uma pasta privada, um projeto e um servidor em loopback. O recibo associa a pasta da geração, o utilizador, o arranque Linux, a porta, o binário e os identificadores T3 do ambiente e do projeto. Antes de executar o auxiliar, cada seguimento verifica o seu SHA-256. A verificação do processo cruza PID, instante de criação, executável, argumentos, escuta e HTTP 200. Um servidor ativo é reutilizado. Se o processo desapareceu e a porta está livre, o auxiliar relança-o sobre os mesmos dados. Uma divergência impede o relançamento.

Cada operação tem um desafio próprio gravado antes do clique. Uma resposta incerta exige `bin/fleet operation resume demo-recover`, que só procura a prova do pedido anterior. A verificação relê o recibo mais recente. O estado final continua a ser `task_verified`. O Fleet não envia um novo pedido de inferência. O T3 pode fazê-lo durante o arranque. Não há vigilância contínua, nova VM nem garantia de que o serviço continua ativo. A retirada verifica o fecho e a remoção da pasta antes do arquivo. O arquivo mantém a reserva até haver prova de libertação.

### Recusas da recuperação

Antes de executar o auxiliar, o seguimento confirma que a pasta privada existe. O auxiliar só emite estas recusas antes de qualquer efeito. Cada uma fica registada no passo e uma repetição com o mesmo `requestId` devolve o mesmo resultado.

| Recibo na VM | `recover` | Limpeza no `destroy` | Repetir a recuperação |
| --- | --- | --- | --- |
| Pasta ausente, porta livre | `failed state_lost` | Concluída sem novo envio. Segue para o arquivo. | Não envia |
| Pasta ausente, porta ocupada | `failed state_lost` | `blocked port_in_use` | Não envia |
| Mesma pasta após novo arranque Linux | `blocked boot_changed`. Não relança. | Remove a pasta se a porta estiver livre | Não envia |
| Identidade diferente | `failed identity_mismatch` | Recusada | Não envia |
| Porta ocupada por outro processo | `blocked port_in_use` | Recusada | Novo pedido envia |
| Base de dados ou ficheiros ilegíveis | `blocked workspace_unreadable` | Recusada | Novo pedido envia |

O novo arranque é reconhecido pelo arranque gravado no carimbo da escuta inicial, com a mesma chave de identidade. O Go exige o arranque original para aceitar uma recuperação, pelo que o adaptador não relança o T3 noutro arranque. Um PID reutilizado com outro instante de criação conta como processo terminado. Linhas de recibo contraditórias deixam o passo `uncertain`. O `verify` devolve a recusa registada até uma recuperação posterior a substituir. O Go converte em `uncertain` qualquer resposta não `ok` de `check_recovery`, exceto `interrupted_run`.

As tarefas criadas antes desta versão continuam a correr o auxiliar fixado no seu registo. A deteção da pasta ausente aplica-se também a elas. As recusas do auxiliar e a limpeza após novo arranque só existem nas tarefas novas. Nas antigas, `recover` devolve `guest_changed`.

## Perfis e prontidão

Antes de abrir o browser, `create` e `verify` recusam o que o adaptador não consegue fornecer:

| Perfil | Resposta | Motivo |
| --- | --- | --- |
| `server: required` | `blocked server_turn_scoped` | A preparação atual para o T3 e apaga o estado temporário antes do fim do turno. A CLI não mantém um serviço disponível. |
| `agentHomeSync: true` | `blocked agent_home_sync_unsupported` | Sem prova de sincronização do Agent Home na VM. |
| `desktop: required` | `blocked desktop_unsupported` | Sem prova de vínculo Desktop a uma tarefa Codex. |
| `os` diferente de `linux` | `blocked os_unsupported` | Codex Cloud corre Linux. |
| `transport` diferente de `tailscale` | `blocked transport_unsupported` | Só a VPN gerida foi usada nos ensaios. |
| Ferramenta exigida fora da lista | `blocked tool_unsupported` | O adaptador não executa comandos vindos do perfil. |

`verified:true` cobre só o lado do adaptador. Inclui a conta, o ambiente Codex, a tarefa ligada ao nonce, o T3 na versão configurada com `environmentId` igual ao pedido e as ferramentas exigidas. `scope`, `peers`, `cpa` e `transport` ficam a cargo do coordenador, que verifica a malha e as integrações. O perfil de exemplo `default` herda `agentHomeSync: true` e `server: required`, pelo que fica bloqueado neste adaptador.

## Testes

```sh
python3 -m unittest discover -s adapters/openai/tests
```

Os testes usam um relay simulado, um HOME temporário e `bash -n` para validar o bloco. `test_hardening.py` cobre a CLI fixada, as recusas da recuperação, a reconciliação da limpeza, pedidos concorrentes em threads com o bloqueio real e falhas de escrita do diário depois do envio. O auxiliar Linux só é compilado. Os seus ramos dependem de `/proc` e não correm no macOS. Não abrem o browser nem fazem pedidos de rede. O executável usa `uv run --script` com `mcp==1.30.0`, a mesma versão dos ensaios. Os testes invocam-no com `python3` num caso que não precisa do MCP.

## Por comprovar

A repetição sem intervenção passou. Falta obter prova independente da libertação da infraestrutura. A reconciliação de um envio sem UUID continua a exigir identificação da tarefa pelo operador. A verificação da CLI pré-instalada, as recusas do auxiliar e a limpeza após novo arranque ainda não correram numa tarefa real. Também não se sabe se o utilizador sem privilégios consegue executar a CLI em `/workspace/.lab-tools`. Se não conseguir, o resultado é `fleet_cli_missing`. O adaptador não declara serviço contínuo nem libertação física. O `destroy` nunca devolve `verified` e o Go mantém a confirmação humana da libertação.
