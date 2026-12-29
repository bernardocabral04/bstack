# Canal instalado nas imagens

**Percurso completo provado com serviços locais, ainda sem prova num fornecedor.** As imagens da Anthropic e do Codex podem incluir o executor `fleet-channel`. Cada geração recebe uma configuração assinada, válida até 15 minutos, para destinos HTTPS fixados na imagem. Em cada destino corre um [recetor](../scripts/images/receiver.py) autenticado, que guarda o estado em disco e serve várias gerações. O [operador do canal](../scripts/images/channel_operator.py) assina, regista nos destinos e fecha. O [piloto de recibos](provision.md) continua a usar o percurso anterior até as frentes 1, 2 e 4 adotarem o contrato abaixo.

| Peça | Onde corre | O que guarda |
| --- | --- | --- |
| `fleet-channel` | VM, instalado na imagem | Política pública. A chave de uso único existe só até arrancar |
| `receiver.py` e `channel.py` | Um par por destino, só em `127.0.0.1` | Chaves temporárias da geração, apagadas ao revogar ou expirar |
| Entrada HTTPS | À frente de cada recetor, com o nome estável | Certificado. Preparada pelo operador |
| `channel_operator.py` | Controlador | Chave de assinatura das configurações |

## O que vai na imagem

| Conteúdo | Origem |
| --- | --- |
| Arranque, validação, identidade e paragem | [channel.py](../scripts/images/channel.py) |
| Leitura do recibo e ciclo do protocolo | Dois excertos textuais de [guest42.py](../scripts/receipt/guest42.py). O gerador recusa o ficheiro se os marcadores mudarem |
| Política pública | Fornecedor, versão da imagem, dois a quatro destinos e chave **pública** de verificação |

A imagem não leva chaves privadas, tokens ou credenciais e não inicia o executor. O SHA-256 do executor identifica o código, a política e os destinos. A configuração tem de citar esse resumo, por isso uma configuração de outra imagem é recusada.

Caminhos: `/usr/local/bin/fleet-channel` na Anthropic e `/workspace/.lab-tools/bin/fleet-channel` no Codex. Requer Python 3, OpenSSL 3 e curl em `/usr/bin`.

## Preparar as imagens uma vez

Partir de uma pasta `$img` criada por [build.py](../scripts/images/README.md#preparação-offline) com `--split --check-build`. Usar um OpenSSL 3. O LibreSSL do macOS não serve.

```sh
umask 077
unset CPA_POOL_KEY
ssl=/opt/homebrew/bin/openssl
pub=$(python3 -B scripts/images/channel_config.py --openssl "$ssl" authority "$privado/canal.pem")
out=$(mktemp -d "$HOME/.fleet-image.XXXXXXXX")
python3 -B scripts/images/with_channel.py "$img" "$out" --authority "$pub" \
  --destination https://principal.exemplo.pt --destination https://reserva.exemplo.net --t3
```

1. Carregar `anthropic-channel.sh`, `openai-channel.sh` e as variáveis de `sources.env` nos ambientes privados, como no [guia das imagens](../scripts/images/README.md#instalação). `--t3` só afeta a Anthropic.
2. Acrescentar os destinos à lista de rede de cada ambiente. Fica feito para todas as gerações dessa imagem.
3. Guardar `canal.pem` só no controlador, em modo `0600`. Usar o `deployed.json` desta pasta em `fleet_install.py release --images`.

Um destino é apenas `https://` e um nome DNS em minúsculas, sem porta, caminho ou IP. O gerador recusa `trycloudflare.com`, porque esses nomes mudam em cada execução. A independência entre o principal e a reserva é responsabilidade do operador.

## Instalar sem variáveis de fontes

A partir da RC57, quando o ambiente permite colocar um ficheiro privado no destino antes do arranque, o [construtor da versão](../scripts/install/build_release.py) pode preparar diretamente os dois instaladores com o canal. Usa a chave pública obtida acima e os destinos aprovados.

```sh
python3 -IB scripts/install/build_release.py build "$nova" --version "$versao" \
  --channel-authority "$pub" --channel-destination https://principal.exemplo.pt \
  --channel-destination https://reserva.exemplo.net --staged-fleet
```

- A pasta `base-images/` só serve para confirmar a compilação. Para instalar, usa `images/`. Confere os resumos antes de entregar o ficheiro. O manifesto da versão identifica o binário, o perfil, os scripts e o canal.
- Entrega `images/fleet-linux-amd64.gz` por um meio privado já aprovado. Na VM, executa `bash anthropic-channel.sh /caminho/fleet-linux-amd64.gz` ou o equivalente `openai-channel.sh`. Sem argumento procura o ficheiro no diretório de trabalho. O script verifica o ficheiro comprimido, a CLI e o perfil antes de instalar. Usa o caminho absoluto do Fleet no Codex. O instalador não precisa de Go, de rede nem de variáveis com fontes.
- O T3 é um pré-requisito separado. A opção `--channel-t3` descarrega a versão fixada na preparação da Anthropic e exige os domínios do GitHub. Não foi usada no teste com T3 local.
- Se o ambiente só aceitar texto, omite `--staged-fleet` e usa `images/sources.env`. Não suponhas que o fornecedor aceita a quantidade de variáveis. A opção de ficheiro não carrega nem publica artefactos.

## Preparar os destinos

Em cada máquina de destino, copiar `receiver.py` e `channel.py` para a mesma pasta. Requer Python 3 com SQLite.

```sh
umask 077
unset CPA_POOL_KEY
python3 -IB receiver.py "$HOME/.fleet-receiver" init https://principal.exemplo.pt
python3 -IB receiver.py "$HOME/.fleet-receiver" serve --port 18090
```

`init` aceita uma pasta privada vazia ou por criar. `serve` corre em primeiro plano, escuta só em `127.0.0.1` e deve ficar num serviço do utilizador. Na reserva, usar o outro nome e outra máquina.

A entrada HTTPS tem de:

- apresentar um certificado válido para o nome exato e encaminhar `POST /poll` para a porta local, sem redirecionar;
- limitar pedidos e ligações lentas da Internet;
- não registar o corpo dos pedidos.

Só `/poll` responde por HTTP. Abrir, pedir, fechar e revogar exige correr `receiver.py PASTA OPERAÇÃO` com o mesmo utilizador, localmente ou por SSH. O pedido JSON vai em stdin, por isso as chaves não aparecem na lista de processos.

No controlador, criar um ficheiro privado em modo `0600`. `destinations` tem de incluir todos os destinos da imagem e o comando para chegar a cada recetor:

```json
{
  "version": 1,
  "manifest": "/privado/deployed.json",
  "signingKey": "/privado/canal.pem",
  "openssl": {"path": "/opt/homebrew/bin/openssl", "sha256": "RESUMO"},
  "destinations": {
    "https://principal.exemplo.pt": ["ssh", "principal", "python3 -IB fleet/receiver.py /home/fleet/.fleet-receiver"],
    "https://reserva.exemplo.net": ["ssh", "reserva", "python3 -IB fleet/receiver.py /home/fleet/.fleet-receiver"]
  }
}
```

## Percurso de uma geração

É o mesmo nos dois fornecedores. `CONTROLO` abrevia `python3 -IB scripts/images/channel_operator.py FICHEIRO FORNECEDOR`.

Antes de reservar a primeira máquina, corre `echo '{}' | python3 -IB scripts/images/channel_operator.py FICHEIRO FORNECEDOR check`. O estado `receivers_checked` indica que a chave corresponde à imagem e que os recetores administrativos responderam com a identidade esperada e pelo menos uma vaga. A leitura não reserva vagas e não testa a ligação HTTPS da VM. Uma falha de ligação dá saída 5.

1. **Preparar, na VM.** `fleet-channel prepare NOME N SELO PORTA /caminho/t3` arranca o T3 numa pasta nova e deixa o que os passos seguintes leem. Responde `FLEET_CHANNELPREPARED NOME N`. O selo tem 32 a 64 dígitos hexadecimais. O adaptador Anthropic já cria esta pasta e pode dispensar o passo. No Codex, este comando evita `generation_missing`.
2. **Pedir a chave, na VM.** `fleet-channel key NOME N MARCADOR`, com 16 dígitos hexadecimais. Devolve as linhas `FLEET_CHANNELKEY` e `FLEET_CHANNEL`.
3. **Abrir.** `CONTROLO open` recebe `name`, `generation`, `requestId`, `externalId`, `seal`, `port`, `marker` e `output`, com as linhas do passo 2. Cria as chaves, assina, regista na reserva e no principal e só depois devolve `command`. Opções: `ttl` em segundos, `detach`, `url` e `standby`.
4. **Arrancar, na VM.** Correr `command` tal como veio. Confere o resumo do executor e entrega-lhe a configuração.
5. **Pedir o resultado.** `CONTROLO ask` com `name`, `generation`, `receipt` e, se for conhecido, `result`. Fazê-lo depois de o trabalho publicar `work-RECIBO`, para reduzir a dependência do principal.
6. **Fechar.** `CONTROLO finish` com `name`, `generation` e `receipt`. Espera pelo resultado autenticado, pede à reserva a única ordem de paragem, entrega-a pelo principal e espera pela confirmação da VM. Aceitar apenas `"state": "closed"`. Com `waiting`, repetir. Com `unconfirmed`, reconciliar.

`CONTROLO cancel` fecha uma geração à qual nunca se pediu trabalho. `status` mostra os destinos sem chaves. Todas as operações podem ser repetidas. As saídas são 0 com resposta, 3 com recusa, 5 se um destino não respondeu e 1 nos restantes erros. Com 0, ler sempre `state`.

**Separação de poderes.** O principal lê e entrega. Só a reserva tem a chave que assina ordens de paragem. Um principal comprometido não consegue parar nem cancelar a geração. Pode reter mensagens.

### Se um destino falhar

| Momento | O que acontece |
| --- | --- |
| Reinício do recetor | Retoma do disco. A VM continua |
| Principal perdido depois de a VM calcular o resultado | A VM entrega o resultado à reserva e recebe dela a ordem. `finish` acaba sem o principal |
| Principal perdido antes disso | A VM só insiste no principal. O trabalho continua. Depois de expirar, repetir os passos 2 a 6 com `"url": "https://reserva.exemplo.net"` em `open`, `ask` e `finish` |
| Reserva perdida | Nada para a geração. Depois de expirar, renovar só com o principal, com `url` |

Com `url` e sem `standby`, a geração usa um só destino. Não há cancelamento nem recuperação da ordem nesse modo. A imagem e a lista de rede ficam iguais. `ttl` mais curto reduz a espera pela renovação.

## Contrato da configuração

`channel_config.issue(request, entry, key, openssl, ttl)` é a camada que `open` usa. `entry` é `scripts.FORNECEDOR.channel` em `deployed.json` e `ttl` vem em milissegundos.

| Campo de `request` | Valor |
| --- | --- |
| `job` | `version` 1, `name`, `generation`, `requestId`, `externalId`, `environmentId`, `bootId` |
| `session` | SHA-256 do ID da sessão na Anthropic. Texto vazio no Codex |
| `seal`, `port` | Selo da geração e porta local do T3 |
| `url`, `standby` | Destinos exatos da política, diferentes entre si. `standby` é opcional |
| `cipher` | Chaves `read` e `close`, com `ack` opcional. Com `standby`, exatamente `read`, `close`, `ack` e `standby`, todas diferentes |
| `publicKey` | Chave de `FLEET_CHANNELKEY` |
| `authorityReceipt`, `recoverStop`, `cancelReserved` | Opcionais, com o significado do piloto. Exigem `standby`. O segundo exige o primeiro e o terceiro exige o segundo |

`open` usa sempre os três campos opcionais quando há `standby`. No Codex, `bootId` é o SHA-256 do ficheiro `boot_id`, como no adaptador atual. O primeiro campo de `t3.start` tem de ser igual a `job.bootId`.

Com dois destinos, a configuração ocupa cerca de 1,8 KB.

### Respostas

`FLEET_CHANNELRUN NOME N started` confirma a validação e o arranque. Em primeiro plano, `closed` com código 0 indica que a VM recebeu a confirmação do fecho. A prova de fecho continua a ser a do destino. `FLEET_CHANNELDENIED CÓDIGO` sai com código 3.

| Código | Causa |
| --- | --- |
| `authorization_invalid`, `_early`, `_expired` | Assinatura ou prazo |
| `executor_mismatch`, `provider_mismatch` | Configuração de outra imagem ou fornecedor |
| `destination_denied` | Destino fora da política |
| `generation_missing`, `_mismatch`, `_invalid`, `_insecure` | Pasta, selo, campos ou permissões da geração |
| `not_remote`, `session_invalid`, `session_mismatch`, `boot_mismatch`, `environment_mismatch` | Outra VM, sessão, arranque ou T3 |
| `key_missing`, `key_used`, `key_mismatch`, `key_insecure`, `cipher_invalid`, `keys_invalid` | Chave de uso único |
| `already_running` | O canal da geração já está ativo |
| `generation_exists`, `port_busy`, `service_missing`, `service_failed` | Só em `prepare`. Uma geração existente fica intacta. Uma falha apaga a pasta nova |
| `service_mismatch`, `stop_unconfirmed`, `unconfirmed`, `failed` | Depois do arranque. Tratar como incerto e reconciliar no destino |

Até à chave de uso único, as recusas acontecem sem contactar destinos, gastar a chave ou tocar no T3.

## Renovar, revogar e rodar

- **Expirar.** O executor termina no prazo assinado e deixa o T3 a correr. Os recetores recusam no mesmo instante e apagam as chaves. Uma paragem já iniciada não é interrompida e tem mais 50 s para a confirmação.
- **Renovar.** Repetir os passos 2 a 4. As chaves novas substituem as antigas nos recetores usados. O recibo, o resultado e o tipo de decisão já registados não podem mudar.
- **Revogar.** `CONTROLO revoke` com `name` e `generation`. Apaga as chaves dessa geração em todos os destinos e recusa abri-la de novo, mesmo que a revogação chegue primeiro. Nunca afeta a geração seguinte. Depois de abrir a geração N+1, a N já não pode ser renovada.
- **Revogar com um destino ausente.** A resposta é `uncertain` e os outros ficam revogados. Repetir quando ele voltar. Até lá, uma cópia das chaves pode restar nesse destino, no máximo até ao fim do prazo assinado.
- **Rodar a imagem.** Criar outra chave de assinatura e outra imagem. Deixar de assinar para o manifesto antigo e esperar 15 minutos. Só depois retirar destinos da lista de rede.

A VM não reconhece uma revogação explícita. Fica sem respostas até expirar. O trabalho e o T3 não são parados.

## Trabalho das outras frentes

- **Gestor.** [transport.py](../scripts/receipt/transport.py) ainda exige `trycloudflare.com`, [node.py](../scripts/receipt/node.py) ainda abre túneis temporários e [provision.py](../scripts/receipt/provision.py) ainda pede a confirmação dos domínios em cada execução. Têm de usar `channel_operator.py`. Os bilhetes de admissão continuam a ser do árbitro. O recetor não os substitui.
- **Anthropic.** Substituir a mensagem de [browser.py](../scripts/receipt/browser.py) pelo `command` devolvido por `open`.
- **OpenAI.** O adaptador apaga hoje o T3 antes de acabar o turno. Tem de usar `fleet-channel prepare` ou deixar a mesma pasta, e publicar `work-RECIBO` com os campos de `job`.
- **Distribuição.** A RC56.5 inclui o recetor e o operador nas fontes congeladas e nos pacotes. A imagem de base continua sem o canal. Compõe a variante com `with_channel.py` para os destinos aprovados e usa o manifesto dessa variante.

**Fecho do T3.** A linha de comandos em `/proc` pode ficar vazia antes de a porta fechar. A falha apareceu várias vezes em 12 repetições do ciclo. Tanto o executor da imagem como `guest42.py` esperam agora pelo fim do processo e pela recusa de ligação. Os testes do fecho cobrem também a falta de confirmação da porta.

## Limites

- **Fornecedores.** Falta confirmar em sessões reais a rede para os dois destinos, a continuação do processo depois do turno, com ou sem `--detach`, e o OpenSSL 3. No Codex, falta saber se o utilizador sem privilégios consegue ler `/workspace/.lab-tools`.
- **Variáveis.** Na RC56.5 a base precisa de 29 variáveis e 99 478 bytes. Com o canal são 32 e 110 187 bytes. Só há prova de 17 e 59 417 bytes, no RC33. Confirmar nos fornecedores antes de carregar.
- **Destinos.** Ainda não existem nomes estáveis nem a entrada HTTPS. Não criámos DNS, túneis, serviços permanentes ou contas. Os dois destinos dos testes correm na mesma máquina.
- **Perda do principal.** Entre a abertura e o cálculo do resultado, `guest42.py` só fala com o principal. A recuperação exige expirar e renovar.
- **T3 real.** `prepare` confirmou HTTP 200 em Linux com o T3 0.1.17. A disponibilidade depois do turno na VM continua por provar.
- **Ordem de paragem.** Vale 50 s e não é prolongada. Se a VM não confirmar a tempo, o estado fica `unconfirmed`. Os relógios da VM e da reserva têm de estar certos.
- **Chaves no recetor.** Ficam em claro no SQLite privado enquanto a geração está ativa. São apagadas da base, mas o sistema de ficheiros ou uma cópia de segurança podem conservar blocos antigos. Excluir a pasta das cópias.
- **Capacidade.** Cada recetor aceita 64 gerações ativas. As revogadas e fechadas ficam registadas sem chaves e não há limpeza automática desses registos.
- **Identidade.** No Codex a VM não expõe um ID de tarefa verificável. O vínculo usa a chave de uso único, o selo, o arranque e o T3. Uma VM comprometida pode declarar valores falsos.
- **Laboratório.** `cutOnDelivery` é recusado. Os ensaios de corte que o usam precisam do percurso anterior.

## Testes

```sh
python3 -B -m unittest discover -s scripts/images
python3 -B -m unittest discover -s tests/cloud/rc54/images
python3 -B -m unittest discover -s tests/cloud/rc56/images
```

Os testes do recetor correm no Mac e em Linux. Usam recetores em processos separados e o protocolo de `guest42.py` sem alterações. Os testes do percurso exigem Linux com espaços de nomes de utilizador e OpenSSL 3. Correm os scripts de instalação completos em duas raízes isoladas, com compilador, CLI e T3 simulados, e HTTPS local através de um proxy com lista de destinos. Não contactam fornecedores.

O registo do ensaio tem os resultados e o que cada teste prova.
