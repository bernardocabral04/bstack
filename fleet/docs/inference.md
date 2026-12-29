# Inferência externa pelo Fleet

O cliente corre no coordenador de confiança, num processo separado do T3. Pode terminar o pedido enquanto o servidor reinicia. O [agente ACP](../adapters/inference/fleet_acp.py) lê o histórico e o texto persistido pelo T3 e pede ao Fleet só o que falta. O T3 recebe texto. O coordenador pode executar funções autorizadas durante a inferência. Não altera `resumeInterrupted`, o arranque da VM ou a política da malha.

## Ensaio sem contas

Na raiz do Fleet, com Go, Python 3.11+ e o T3 0.1.16, usa um Mac ou Linux admitido para os testes. O ensaio usa uma pasta temporária e um serviço HTTP local com dados sintéticos. Não requer chave real nem configurações pessoais.

```sh
go build -trimpath -o bin/fleet ./cmd/fleet
python3 -B scripts/smoke_inference.py "$(command -v t3)"
python3 -B scripts/smoke_bridge.py "$(command -v t3)"
python3 -B scripts/smoke_bridge.py "$(command -v t3)" --coordinator
```

O ensaio no Mac interrompeu o T3 com SIGKILL em três momentos. Cada cenário recuperou o ambiente e a conversa originais e fez um único pedido ao simulador do CPA. O Fleet confirmou automaticamente o SHA-256 do texto integral após a conclusão do turno.

| Estado no corte | Entrega após reinício |
| --- | --- |
| Fluxo HTTP aberto, ainda sem texto no T3 | 23 caracteres |
| 8 caracteres persistidos, em transmissão | 15 caracteres |
| 23 caracteres persistidos, em transmissão | Nenhum texto adicional |

Nos dois últimos casos, um intermediário de teste interrompe a entrega ACP depois de o Fleet ter guardado a resposta completa. O T3 pode mostrar os fragmentos em mensagens diferentes. Num quarto cenário, o SIGKILL atingiu o cliente enquanto esperava pela conclusão do fluxo. O novo processo devolveu `uncertain` sem repetir o pedido.

O segundo ensaio abriu duas conversas em simultâneo no mesmo T3, com pergunta, nome da ferramenta, argumentos e `call_id` iguais. O servidor de teste esperou pelos dois pedidos antes de responder. Cada execução criou um ficheiro próprio e o adaptador terminou sem devolver o recibo. Depois de matar o T3 com SIGKILL, o ensaio reiniciou-o, consultou os dois efeitos e confirmou as respostas pela ordem inversa. Houve quatro pedidos HTTP ao simulador, um inicial e uma continuação por conversa. Ficaram dois ficheiros até à remoção da pasta temporária. Esta prova usou a caixa de correio remota no mesmo Mac, sem rede entre máquinas nem quota do CPA Work.

Com `--coordinator`, o teste mantém o T3 ativo e envia SIGKILL aos dois processos da CLI após a escrita durável e antes da resposta da ferramenta. No RC7, com Codex Cloud e CPA Work, o supervisor iniciou outro controlador e outro recetor local. A recuperação exigiu o mesmo endereço, a mesma política e o histórico original aprovado. A sequência observada foi de dois `apply` e dois `lookup`. Se o serviço não puder comprovar um efeito por chave, o Fleet mantém a incerteza.

O RC4 usou o CPA Work real com um controlador de laboratório. O RC5 confirmou a recuperação com a CLI integrada, um T3 remoto no Codex Cloud e uma inferência real pelo CPA Work.

## Autorizar um destino

Acrescenta à [política privada](operations.md#política-para-operações-reais) do coordenador uma entrada por máquina. O exemplo é fictício. Usa o ID e a geração devolvidos por `fleet inspect trial --managed --json`. A máquina precisa de estar em `ready` ou `task_verified` com o perfil aprovado. Se o perfil definir um pool CPA, a política deve indicar o mesmo. Esta autorização é independente de `trusted` e não concede acesso T3 entre máquinas.

```json
{
  "inference": {
    "trial": {
      "generation": 1,
      "environmentId": "SUBSTITUIR",
      "pool": "work",
      "address": "127.0.0.1:8318",
      "model": "gpt-6-luna",
      "keyFile": "/caminho/privado/chave-do-cliente"
    }
  }
}
```

O endereço é um IP literal de loopback ou da gama 100.64.0.0/10 com porta. Confirma previamente o destino e o pool. O endereço por si só não autentica o servidor. Usa apenas loopback ou um transporte privado autenticado. O Fleet usa HTTP direto, sem proxy, redirecionamentos ou escolha automática de outro pool. A chave de cliente é lida de um ficheiro regular privado 0600 do operador, sem ligações simbólicas. Mantém o ficheiro fora do Git e das VMs. O Fleet não descobre chaves nem consulta contas OAuth. Cada nova execução autorizada pode consumir quota. O orçamento de criação de máquinas não limita estas chamadas.

## Ligar o T3 local

A ponte fornecida destina-se a um T3 dedicado no coordenador de confiança, com várias conversas na instância ACP `external`. A ponte cruza `T3CODE_THREAD_ID` com o `nativeThreadId` da tentativa atual e o `sessionId` ACP. Uma associação ausente ou ambígua bloqueia o pedido. O texto da pergunta nunca escolhe a conversa. O exemplo mostra apenas a entrada a configurar em `providerInstances` desse T3. Substitui os caminhos absolutos e os dois últimos argumentos. Não instales a política e a chave do coordenador num convidado remoto.

```json
{
  "external": {
    "driver": "acpRegistry",
    "displayName": "Fleet",
    "enabled": true,
    "config": {
      "source": "local",
      "commandPath": "/caminho/python3",
      "commandArgs": ["-IB", "/caminho/fleet/adapters/inference/fleet_acp.py", "serve", "/caminho/fleet/bin/fleet", "/caminho/t3/userdata", "trial", "1"]
    }
  }
}
```

Usa o modelo ACP `default`. O modelo efetivo fica fixado pela política do Fleet. A ponte lê a projeção SQLite v2 em modo de leitura e espera texto alternado do utilizador e do assistente, sem anexos. Após uma execução cancelada, exige a instrução de continuação do T3 0.1.16 e consulta o pedido original. A opção de continuação do T3 tem de estar ativa para haver uma nova chamada ACP. A ponte não liga essa opção nem reinicia serviços. Depois de uma resposta, tenta confirmar a gravação no T3. Se a projeção demorar ou a ponte terminar cedo, é possível verificar novamente a última execução concluída com `confirm` em vez de `serve`, mantendo os restantes argumentos e acrescentando `--thread ID_DA_CONVERSA` quando existir mais de uma.

## Ponte para um T3 remoto

O [coordenador](../adapters/inference/coordinator.py) mantém um objeto `RemoteTurn` por execução aprovada. Na máquina remota, [mailbox.py](../adapters/inference/mailbox.py) liga o agente ACP a uma pasta privada de pedidos. Instala-o ao lado de `fleet_acp.py` e configura a instância `external` com os argumentos `-IB /caminho/mailbox.py /caminho/t3/userdata /caminho/privado`. Usa uma pasta 0700 reservada ao ambiente. `Mailbox(raiz).turn(pedido)` seleciona a subpasta pelo SHA-256 do vetor JSON compacto de ambiente, conversa e execução original. A opção `--single-turn` preserva o formato do piloto RC5. O convidado dispensa o binário Fleet, acesso direto ao CPA e a chave do pool.

1. O agente lê a projeção da conversa e grava o SHA-256 do pedido original em `intent`. O pedido contém `environmentId`, `threadId`, `runId` e `messages`. A serialização é JSON de Python com chaves ordenadas, separadores compactos e caracteres não ASCII escapados.
2. O coordenador verifica a identidade e reconstrói o pedido aprovado localmente. `RemoteTurn` compara o resumo antes de permitir `start`. A continuação do T3 consulta a resposta pendente sem iniciar outra inferência.
3. Depois de uma leitura estável do texto já persistido, `handoff` reserva o sufixo. O transporte passa o pacote ao convidado, que compara o pedido e o resumo da resposta completa em `Mailbox.stage`. O pacote contém texto em Base64. Usa um canal privado e autenticado. Base64 não assegura confidencialidade.
4. O agente lê o histórico novamente e grava `issued` antes de entregar texto. Só grava `confirmed` depois de verificar a resposta completa na execução concluída. O coordenador cruza o pedido, o SHA-256 e o tamanho em bytes antes de confirmar no Fleet. Uma falha entre a reserva e a entrega pode exigir reconciliação manual.

O controlador RC5 usa a tarefa original do Codex Cloud como transporte de uma pergunta sintética já conhecida. Os recibos e a resposta passam pela conversa do fornecedor. Não uses esse transporte com conteúdo privado. A prova de integridade depende do operador e da sessão autenticada. Não é uma atestação independente da VM. A ponte não expõe portas na cloud, não inicia conversas arbitrárias e não substitui uma ligação permanente a várias sessões.

## Contrato de linha de comandos

```sh
bin/fleet inference start trial --generation 1 --json < pedido.json
bin/fleet inference status trial --generation 1 --json < identidade.json
bin/fleet inference reconcile trial --generation 1 --json < pedido.json
bin/fleet inference resume trial --generation 1 --json < leitura.json
bin/fleet inference confirm trial --generation 1 --json < final.json
```

Os cinco comandos aceitam JSON por stdin. Mantém também o stdout de `resume` privado. Acrescenta `--simulate` aos comandos para usar uma máquina criada no simulador e a resposta fixa `Resposta simulada pelo Fleet.`, sem rede.

```json
{
  "environmentId": "SUBSTITUIR",
  "threadId": "conversa-original",
  "runId": "execucao-original",
  "messages": [{"role":"user","text":"Pergunta de exemplo"}]
}
```

- **start** recebe o documento acima com o histórico completo até à pergunta original. O ID da execução faz parte da chave de idempotência. Nunca o substituas pelo da continuação. O Fleet regista a intenção antes do POST para `/v1/responses`. Valida a conclusão, o modelo, o ID da resposta e a correspondência entre fragmentos e texto final. Devolve metadados, sem texto.
- **status** recebe apenas os três identificadores. Consulta o recibo sem enviar nada ao CPA.
- **reconcile** usa o mesmo documento de `start`. Só o coordenador de confiança deve pedi-lo. Se a ferramenta ficou sem confirmação, consulta a chave original. Quando houver prova, pode fazer o próximo pedido pago ao CPA e executar novas chamadas autorizadas. Não repete um POST já reservado.
- **resume** recebe o mesmo documento de `start` e o campo `persisted` com a concatenação exata dos fragmentos já guardados, ou a cadeia vazia. Só `data.suffix` pode ser entregue. Se já estiver tudo presente, devolve `complete` sem texto. Um prefixo divergente bloqueia a entrega. Se já houve uma entrega e o prefixo não avançou, o resultado é incerto. Volta a ler o destino antes de agir.
- **confirm** exige o histórico original e `persisted` com a resposta inteira após a conclusão do turno. Confirma o resumo e retira o texto do registo lógico. O mesmo pedido pode voltar a ser confirmado.

O Fleet guarda um resumo do histórico original. Durante um turno com ferramentas, guarda também os itens de resposta e resultados intermédios necessários para continuar. Substitui-os pelo texto final e pelos recibos ao concluir a inferência. A intenção fica na base do coordenador e cada resposta num SQLite privado em `inference/` ao lado dessa base. Preserva ambos. Uma intenção sem resultado significa que o pedido pode estar ativo ou perdido. Uma quebra entre a reserva do sufixo e a sua gravação também pode exigir reconciliação manual. O código de saída 5 não autoriza repetir a inferência. A confirmação não garante apagamento físico, faturação única nem execução única de ferramentas. A CLI confia na leitura fornecida pelo adaptador. O limite é de 255 mensagens, 1 MiB de texto de entrada e 1 MiB de resposta, com cinco minutos de prazo HTTP.

## Ferramentas com efeitos externos

Para trabalhos que podem mudar de máquina, usa o [controlo no destino](continuity-effects.md). Exige maioria antes do envio e impede a troca de titular enquanto houver um efeito por confirmar. A descrição seguinte também se aplica à configuração direta, que não inclui esse controlo.

Por omissão, o Fleet só pede texto. Para autorizar uma operação, acrescenta `tools` à entrada da máquina em `inference` na política privada. Usa os IDs exatos das conversas autorizadas e o resumo devolvido por `bin/fleet adapter digest /caminho/privado/fleet-record --json`. A configuração abaixo é ilustrativa.

```json
{
  "tools": [{
    "name": "record_note",
    "description": "Grava uma nota privada de até 500 caracteres.",
    "parameters": {"note": "Conteúdo da nota"},
    "threads": ["mcp:conversa-a", "mcp:conversa-b"],
    "path": "/caminho/privado/fleet-record",
    "sha256": "SUBSTITUIR"
  }]
}
```

O [exemplo](../examples/fleet-record) precisa de Python em `/usr/bin/python3` e de uma pasta `records` 0700 ao lado do executável, num diretório privado fora do projeto. Cria o ficheiro por ligação exclusiva usando o identificador do pedido. A consulta lê esse ficheiro. O modelo recebe apenas o recibo da gravação.

A autorização permite ao modelo usar a função sem nova confirmação em qualquer turno dessas conversas. O adaptador corre com os privilégios do operador. A lista de variáveis de ambiente é mínima e o processo não recebe a chave CPA. Isto não constitui uma sandbox. Usa executáveis autónomos de confiança que validem o destino e os limites de negócio. Mantém chaves, caminhos e comandos fora dos argumentos do modelo. O conteúdo devolvido pela ferramenta segue para o CPA. Trata-o como informação potencialmente sensível e não fiável.

### Contrato do adaptador

O Fleet verifica o executável e o SHA-256 e chama-o diretamente, sem shell. O pedido chega em JSON por stdin. Em `apply` recebe os argumentos validados. Em `lookup` recebe apenas a versão, a ação, o nome e a mesma chave. A consulta tem de ser de leitura. O adaptador deve usar a chave de idempotência também no serviço externo e confirmar o efeito nesse serviço antes de responder.

```json
{"version":1,"action":"apply","tool":"record_note","requestId":"<64 hex>","arguments":{"note":"ensaio"}}
```

A saída de sucesso exige código zero e um único documento em stdout. O prazo é de 20 segundos, a resposta tem até 16 KiB e o resultado até 8192 bytes.

```json
{"version":1,"status":"applied","requestId":"<mesma chave>","output":"recibo do serviço"}
```

O Fleet oferece até 16 funções com até 16 parâmetros de texto obrigatórios por função. Exige `response.completed` com uma chamada concluída de cada vez. Valida os argumentos, recusa campos adicionais e limita cada turno a quatro efeitos e cinco pedidos ao CPA. A continuação inclui os itens finais da resposta anterior e `function_call_output`, com `store: false`. Só a resposta final é entregue ao T3.

### Interrupções

| Sinal | Comportamento |
| --- | --- |
| `effect_unconfirmed` | A intenção foi gravada antes de executar a ferramenta. `reconcile` só consulta essa chave. Mesmo que o processo tenha morrido antes da escrita, o Fleet não repete `apply`. |
| `continuation_pending` | O resultado já está gravado. Uma única reconciliação pode reservar o próximo POST. |
| `inference_unconfirmed` | Um POST pode ter sido enviado. A CLI não o volta a enviar. |
| `tool_rejected` | Ferramenta, argumentos, executável ou repetição recusados. As ações anteriores podem já ter produzido efeitos. |

`status` é de leitura. `effects` expõe nomes, identificadores e resumos, sem argumentos nem resultados em claro. Para a mesma execução, a CLI recusa a reutilização do identificador de chamada ou do mesmo conjunto de argumentos normalizados na mesma ferramenta. A proteção não abrange pedidos semanticamente equivalentes com argumentos diferentes nem outra execução original. Uma alteração à autorização relevante impede retomar o pedido anterior. A revogação não interrompe um processo já iniciado.

O agente pode esperar cerca de cinco minutos por uma reconciliação. O coordenador remoto usa `RemoteTurn.reconcile()` com o pedido original aprovado e só avança para `handoff` com um recibo `saved`. Se a confirmação externa continuar em falta, verifica o destino. Não inventes outro ID para contornar a incerteza. O controlador RC5 continua limitado à pergunta de laboratório. O RC6 validou duas conversas no Codex Cloud, a gravação controlada de duas notas no Mac e a reconciliação com o CPA Work real. O transporte contínuo entre máquinas e os efeitos em serviços de terceiros ainda precisam de validação.

## Passagem entre coordenadores

A opção `journals` na política privada permite transferir uma execução com ferramentas uma vez, do coordenador principal para um de reserva. Prepara os dois antes de iniciar. O segundo recebe autorização para continuar a inferência. O inventário, a gestão da máquina e os restantes pedidos ficam no primeiro.

Em cada máquina, configura `profiles` e `inference` para o mesmo perfil aprovado, nome, geração, ambiente, pool, modelo, endereço e ferramentas. Usa uma chave local em cada máquina. Os caminhos dos executáveis podem diferir, mas o conteúdo, os parâmetros e a autorização da conversa têm de coincidir. Confirma que os dois executáveis consultam o mesmo serviço externo por chave e que o endereço do CPA identifica o mesmo destino de confiança em ambos os lados. Um endereço de loopback é local a cada máquina.

No principal, acrescenta uma entrada como esta. O executável de transporte pertence ao operador e tem o SHA-256 indicado por `fleet adapter digest`.

```json
{"journals":{"trial":{"id":"piloto","path":"/privado/diario","sha256":"SUBSTITUIR"}}}
```

O transporte envia o stdin sem alterações e devolve só o stdout de `/caminho/fleet journal-io /privado/diarios primary` no destino. Usa um canal autenticado e cifrado, com máquina, comando, diretório e papel fixos. Não encaminhes o agente SSH. O processo recebe apenas PATH e LANG e tem 25 segundos. O protocolo interno transporta dados privados, incluindo argumentos, resultados e respostas. É exclusivo de coordenadores de confiança. Nunca o disponibilizes como ferramenta do modelo.

Na reserva, usa um estado Fleet próprio, sem máquina ou geração local com esse nome. Preenche os dados a partir da identidade aprovada do destino e do perfil. O diretório é local à reserva, privado, modo 0700, sem ligações simbólicas. Não montes SQLite por rede.

```json
{"journals":{"trial":{
  "id":"piloto",
  "directory":"/privado/diarios",
  "standby":{
    "name":"trial","generation":1,"provider":"openai","port":19012,
    "externalId":"SUBSTITUIR","environmentId":"SUBSTITUIR",
    "profile":"openai-task","digest":"sha256:SUBSTITUIR"
  }
}}}
```

1. Executa `start` no principal. O diário reserva o primeiro POST antes do envio e regista cada intenção antes da chamada externa. Os dois lados precisam de acesso independente ao histórico original autorizado.
2. Após verificar a falha do principal e a identidade do destino, executa na reserva `bin/fleet inference takeover trial --generation 1 --json < pedido.json`. Usa exatamente o pedido original. A transferência exige um efeito pendente, um resultado pronto para continuação ou uma resposta ainda por confirmar. A operação devolve `transferred` sem enviar dados ao CPA nem chamar ferramentas. Se perderes o recibo, consulta `status` com os três IDs na reserva. Só a instalação vencedora consegue prosseguir.
3. Na reserva, usa `reconcile` se necessário, depois `resume` e `confirm` com leituras verificadas do T3. Uma ferramenta pendente só admite consulta pela chave original. Um POST reservado sem resposta impede a transferência. Uma entrega já reservada exige progresso no destino antes de disponibilizar outro sufixo.

O diário guarda uma revisão e a identidade do escritor por execução. Uma transação SQLite compara ambos antes de aceitar alterações. A reserva vencedora precisa de preservar a sua própria base local. Nunca clones essa base para um segundo escritor. A transferência impede novos avanços pelo coordenador antigo, mas não cancela chamadas já em curso. O serviço externo continua responsável pela idempotência. O sistema pressupõe coordenadores de confiança, um único diário durável e ausência de reversões a cópias antigas. A perda do diário bloqueia a recuperação. Por omissão a passagem é manual. Para ativar a deteção de inatividade por execução, consulta a [recuperação autónoma](#recuperação-autónoma-por-execução).

O RC8 usa dois estados isolados. Para o reproduzir sem contas, usa `python3 -B scripts/smoke_bridge.py "$(command -v t3)" --takeover`.

### Ensaio entre o Mac e o Ryzen

Na raiz do projeto, compila a mesma versão para as duas plataformas. No Mac, com acesso SSH já autorizado a `linux-box-1` e as duas máquinas admitidas pelo Fleet, executa o ensaio sem contas.

```sh
go build -trimpath -o bin/fleet ./cmd/fleet
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -o bin/fleet-linux-amd64 ./cmd/fleet
~/.agents/bin/agent-home fleet run --suite -- python3 -B scripts/smoke_bridge.py "$(command -v t3)" --ryzen
```

O controlador inicia o executor Linux na fila do Fleet por SSH. O modo `--ryzen-work` exige o contexto autenticado Work no Mac e consome inferência real. Usa uma pasta privada nova por execução e dois pedidos sintéticos. O relatório RC8 explica as dependências que permanecem no Mac.

## Recuperação autónoma por execução

Para uma execução com ferramentas e diário partilhado, coloca `failoverSeconds` na entrada de `journals` dos dois coordenadores antes de `start`. O valor tem de coincidir. Zero ou ausência mantém a passagem manual. O intervalo permitido é de 3 a 3600 segundos. Escolhe um prazo que comporte os atrasos do transporte, as pausas do sistema e a contenção no diário. O valor curto do ensaio serve para testar o corte.

O principal pode usar a máquina gerida habitual. Para um coordenador só de inferência sem máquina nem geração local, a opção `primary` aceita a mesma identidade explícita que `standby` e exige a recuperação autónoma configurada. É uma autorização para iniciar pedidos nas conversas concedidas. Nunca declares ambos os papéis na mesma entrada. Confirma a identidade do destino por uma via independente antes de conceder esta autorização. Mantém os caminhos e as chaves locais a cada instalação.

Na reserva, usa o diretório local da autoridade SQLite. Inicia um processo por pedido aprovado, com a mesma entrada de `start`, incluindo o histórico original. A reserva pode começar a observar antes do primeiro pedido.

```sh
bin/fleet inference watch trial --generation 1 --json < pedido.json
```

O principal renova o sinal de atividade a cada terço do prazo enquanto processa a inferência com ferramentas. A reserva mede o tempo sem alteração da revisão ou do sinal com o seu relógio monotónico. Se o observador reiniciar, recomeça a contagem. Uma atualização no momento da eleição invalida a tentativa. Com o prazo cumprido e o estado ainda igual, a reserva adquire a posse por transação e executa `reconcile`. Se outra reserva ganhar, a instalação perdedora fica impedida de continuar. O modo manual `takeover` continua disponível como intervenção explícita do operador.

- Antes de existir uma intenção, `watch` aguarda até receber o pedido ou ser interrompido. Não inicia uma inferência nova.
- Uma ferramenta pendente exige consulta pela chave original. Uma resposta incerta do serviço requer nova evidência. Um POST reservado sem confirmação devolve `inference_unconfirmed` e impede o reenvio.
- Com `saved`, o adaptador de confiança verifica o estado do T3, reserva o sufixo com `resume`, entrega-o e usa `confirm` depois de verificar a persistência. A reserva precisa do acesso ao T3 e à ferramenta mesmo com o principal indisponível. `watch` não envia texto diretamente para a conversa.
- Se o coordenador já confirmou a resposta, o observador termina com `confirmed`. A reserva vencedora pode reabrir o seu próprio diário. Uma segunda transferência exige intervenção.

A falta de sinais demonstra inatividade observada. Uma falha de rede ou uma pausa longa também a podem causar. A proteção contra duplicação depende da autoridade única, das verificações de posse e da idempotência da ferramenta. O protocolo não interrompe uma chamada que o destino já aceitou. Não há deteção global de máquinas ou instalação automática de serviços permanentes.
