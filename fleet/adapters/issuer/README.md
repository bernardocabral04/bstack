# Emissor CPA partilhado · `fleet-issuer`

[Início](../../README.md) · [Renovação](../../docs/renewal.md) · [Verificador de integrações](../integrations/README.md#cpa-por-autorização-limitada) · Prova RC32

**Validado com um CLIProxyAPI real de laboratório e, antes disso, entre processos independentes.** O `fleet-issuer` é o emissor operacional das autorizações CPA limitadas. Corre num anfitrião do operador, separado dos coordenadores, e é o único que guarda a credencial de gestão do pool. Guarda também o estado de cada autorização. Assim, um coordenador eleito depois de uma troca retoma a renovação sem `grants.json` local, depois de provar a identidade da máquina. O [`fleet-cpa-backend`](#backend-do-cliproxyapi) altera as chaves do pool pela API de gestão do CPA. Falta ligá-lo ao pool Work ativo, o que exige a credencial de gestão e uma decisão do operador.

Dois ficheiros Python independentes, só com a biblioteca padrão. O `openssl` só é usado para criar certificados.

## Papéis

| Onde | O quê |
| --- | --- |
| Anfitrião do emissor | `fleet-issuer serve DIR`, com a política, a chave mestra, o certificado do servidor, o estado e o backend de gestão do pool |
| Cada coordenador | Uma cópia de `fleet-issuer`, fixada por SHA-256 em `pools.REF.grant` do verificador, com `argv: [CAMINHO, "client", CONFIG]`, e um certificado de cliente próprio |
| Pool | Só recebe chaves do backend do emissor. Os coordenadores e as VMs nunca veem a credencial de gestão |

## Instalar

Em cada passo, `umask 077` e `unset CPA_POOL_KEY`. Nenhum comando recebe segredos em argumentos.

1. **Emissor.** `fleet-issuer init DIR 100.x.y.z 8443` cria `DIR` com `0700`, `issuer.secret` (32 bytes aleatórios), o certificado do servidor e `config.json`. Imprime `{"issuer":"<sha256>"}`, a impressão do certificado que cada cliente fixa. O endereço tem de ser privado: tailnet, RFC 1918 ou loopback.
2. **Pool.** Em `config.json`, `pools.REF` com `ttlSeconds` (900 a 86400) e `backend` (`argv` absoluto e `sha256`). Para o CLIProxyAPI, segue a [configuração do backend](#backend-do-cliproxyapi).
3. **Coordenador.** `fleet-issuer keygen DIR ID` cria `client.key` e `client.pem` e imprime o SHA-256. Copia só o `client.pem`, que é público, para o emissor.
4. **Registo.** No emissor, `fleet-issuer add-client DIR ID client.pem POOL MÁQUINA[,MÁQUINA]`. Opcionalmente, `maxIssuesPerHour` (1 a 120, 12 por omissão) em `clients.ID`. Reinicia o `serve`, que só lê a política ao arrancar.
5. **Cliente.** No coordenador, um `client.json` `0600`: `{"version":1,"url":"https://100.x.y.z:8443","issuer":"<sha256>","cert":"/…/client.pem","key":"/…/client.key"}`.
6. **Verificador.** Em `pools.REF`: `"grantState": "issuer"` e `"grant": {"argv": ["/…/fleet-issuer", "client", "/…/client.json"], "sha256": "<sha256 do fleet-issuer>"}`. Ver [modo partilhado](../../docs/renewal.md#estado-no-emissor-partilhado).

O `serve` corre em primeiro plano. Fica com o operador decidir se o arranca à mão ou com um supervisor (launchd, systemd). Este repositório não instala nenhum serviço.

## Segurança

- **Transporte.** TLS 1.3 mútuo. O cliente fixa o SHA-256 do certificado do servidor e só envia o pedido depois de o comparar. O servidor só aceita certificados registados e identifica o cliente pelo SHA-256 do certificado.
- **Limites por cliente.** Pools e nomes de máquina permitidos (até 64) e emissões por hora. Uma operação fora do âmbito é recusada antes de ler o estado.
- **Chaves.** Nunca são guardadas. Cada chave é `fg1-` seguido de HMAC-SHA256 da chave mestra sobre o pool e o ID da autorização, para que a repetição de um pedido devolva a mesma chave. O estado só guarda o SHA-256. A chave só sai na resposta TLS ao cliente e, no anfitrião do emissor, pelo stdin do backend.
- **Ficheiros.** `DIR`, a política, o estado, a chave mestra e os certificados têm de pertencer ao utilizador, com `0700` e `0600`, sem ligações simbólicas e fora de qualquer repositório Git.
- **Registo.** O `stderr` do `serve` mostra só a hora, a operação, o cliente, o nome, a geração e o resultado.

## Contrato para o verificador

`fleet-issuer client CONFIG OPERAÇÃO ARGS…` responde com uma linha JSON e saída 0. A saída 3 garante que nada foi emitido. A saída 4 significa sem resposta ou com uma resposta inválida.

| Operação | Argumentos | Resposta |
| --- | --- | --- |
| `issue` | `NOME GERAÇÃO AMBIENTE POOL IDEXTERNO MÁQUINA` | `{"version":1,"pool","grant","key","expiresAt"}` |
| `lookup` | os mesmos | `absent`, `superseded`, `mismatch`, `retired` (geração retirada sem nunca ter recebido uma autorização), ou `active`/`revoked` com `grant`, `fingerprint`, `expiresAt`, `renewals`, `pending` opcional (`renewal`, `grant`, `fingerprint`, `expiresAt`, `stale`, `mine`) e `lost` opcional. Nunca uma chave |
| `renew` | `NOME GERAÇÃO AMBIENTE POOL GRANT RENOVAÇÃO` | Como no [contrato do emissor](../../docs/renewal.md#contrato-do-emissor) |
| `status` | os mesmos | `absent`, `revoked` ou `issued` sem chave |
| `confirm` | os mesmos | `confirmed` com o `grant` novo |
| `revoke` | os mesmos | `revoked`, `absent` ou `busy` |

`MÁQUINA` é a impressão `m1-` observada pelo verificador. `issue` liga a autorização à identidade provada. `lookup` só devolve o estado se a geração, o ambiente, o ID externo e a máquina coincidirem.

## Regras

- **Uma autorização por geração.** `issue` devolve a autorização atual enquanto faltarem mais de 10 minutos. Só emite outra se a atual tiver expirado. Uma geração maior retira do pool todas as chaves da anterior. Uma geração menor é recusada (`stale_generation`).
- **Uma renovação de cada vez.** `renew` só parte da autorização atual, ainda válida e sem outra renovação pendente. Caso contrário, devolve `refused`. O mesmo ID de renovação devolve a mesma autorização. A nova termina sempre depois da atual.
- **Confirmação.** A nova fica `pending` até `confirm`. Só então passa a ser a atual e a anterior sai do pool. Qualquer cliente autorizado pode confirmar, depois de o verificador provar a chave nova a partir do destino.
- **Chave perdida.** `revoke` retira do pool a chave de uma renovação por confirmar, nunca a atual. Durante `pendingGraceSeconds` (2000 por omissão, mínimo 5), só o cliente que a pediu a pode retirar. Os restantes recebem `busy`. Depois, `status` dessa renovação devolve `absent` e uma nova renovação é possível.
- **Gestão do pool.** Antes de acrescentar uma chave, regista a intenção. Se o backend falhar, tenta retirar a chave e responde `refused`. Uma intenção deixada por um processo interrompido é anulada e retirada na operação seguinte.
- **Validade.** O CPA não expira chaves sozinho. Em cada operação, em cada minuto do `serve` e em `fleet-issuer sweep DIR`, o emissor retira do pool as chaves expiradas, substituídas, perdidas ou revogadas. Uma remoção falhada é repetida e aparece em `lost` até ser confirmada.
- **Revogação.** `fleet-issuer revoke DIR POOL NOME`, no anfitrião do emissor, retira todas as chaves da máquina e marca a geração como revogada. A saída 5 indica chaves ainda por retirar. Uma geração revogada nunca volta a receber uma autorização.
- **Revogação condicional.** `fleet-issuer revoke-generation DIR POOL NOME GERAÇÃO AMBIENTE` só revoga se essa for a geração registada para esse ambiente. Compara e revoga no mesmo bloqueio do estado, por isso uma geração emitida entretanto fica intacta. Com `-` em vez do ambiente, compara só a geração. Responde com `state` e `stillInPool`:

  | Saída | `state` | Efeito |
  | --- | --- | --- |
  | 0 | `revoked` | Geração revogada e sem chaves no pool |
  | 5 | `revoked` | Geração revogada, com chaves ainda por retirar em `stillInPool` |
  | 3 | `superseded`, `absent`, `mismatch` | Nenhum. Há uma geração mais recente, esta nunca foi emitida ou o ambiente é outro |
  | 2 ou 4 | Sem resposta | 2: argumentos inválidos, sem efeito. 4: emissor indisponível. Repete o pedido |
- **Retirada de uma geração.** `fleet-issuer retire-generation DIR POOL NOME GERAÇÃO AMBIENTE` serve para uma geração que saiu da frota, tenha ou não recebido uma autorização. Se foi emitida, revoga-a como `revoke-generation`. Se não foi, fecha-a: um pedido atrasado dessa geração, ou de uma anterior, é recusado para sempre sem contactar o pool. É o comando que a [malha](../mesh/README.md#autorização-cpa-na-retirada) usa quando o emissor ainda não conhece a geração.

  | Saída | `state` | Efeito |
  | --- | --- | --- |
  | 0 | `revoked` | Geração emitida, revogada e sem chaves no pool |
  | 0 | `retired` | Geração nunca emitida e fechada. Repetir dá a mesma resposta |
  | 5 | `revoked` | Geração revogada, com chaves ainda por retirar em `stillInPool` |
  | 3 | `superseded`, `mismatch` | Nenhum. Há uma geração mais recente registada ou o ambiente é outro |

  Só fecha o nome e as gerações até à indicada. As chaves de outra geração ainda registada continuam até ao seu próprio corte ou ao fim do prazo, sem renovação. `show` apresenta uma geração fechada como `revoked`, sem chaves, quando o nome não tem outro registo.
- **Interrupção.** As revogações gravam a decisão antes de falar com o pool. Se o processo morrer a meio, a geração continua revogada e a operação seguinte retira as chaves que faltarem.
- **Chave mestra.** O estado guarda um identificador da chave mestra. Sem a chave (`not_configured`) ou com outra (`secret_mismatch`), o emissor não arranca. Para recuperar, revoga as máquinas afetadas, cria outro `DIR` e emite para gerações novas.
- **Histórico.** Autorizações sem efeito no pool são apagadas do estado ao fim de 7 dias.

## Backend do pool

`ARGV… add POOL GRANT EXPIRA` e `ARGV… remove POOL GRANT`, ambos com a chave no stdin. A saída 0 só com confirmação do pool. Um `remove` de uma chave ausente também tem de dar 0. O emissor passa o seu PID em `FLEET_ISSUER_PID`. Uma última linha `nome: razão` no stderr aparece no registo do emissor.

### Backend do CLIProxyAPI

O [`fleet-cpa-backend`](fleet-cpa-backend) usa `/v8/management/config/access/api-keys`. Foi testado com o CPA 8.1.27 e 8.1.37. Corre no anfitrião do emissor e precisa de um ficheiro `0600` por pool, fora de repositórios:

```json
{"version": 1, "pool": "work", "url": "http://100.x.y.z:8318",
 "serverId": "<server.server-id do pool>", "managementKey": "/…/work-management.key"}
```

1. Guarda a credencial de gestão desse pool no ficheiro indicado em `managementKey`, com `0600`.
2. Corre `fleet-cpa-backend CONFIG check` sem `serverId`. Só lê. Compara o `serverId` devolvido com o do pool pretendido e acrescenta-o. Sem ele, o backend recusa escrever.
3. Repete `check`. A saída 0 confirma a identidade, o acesso à gestão e que o pool recusa pedidos anónimos. Mostra só contagens.
4. Em `config.json` do emissor, usa `"argv": ["/…/fleet-cpa-backend", "/…/work.json"]` e o SHA-256 do executável.

- **Escrita condicional.** A gestão do CPA substitui a lista inteira. Cada escrita leva a versão lida em `If-Match`. Se outro cliente ou o operador mudou a configuração, o CPA recusa e o backend volta a ler. As chaves dos outros clientes passam pela memória do processo e nunca são registadas.
- **Confirmação.** O CPA responde antes de aplicar a mudança. O backend só termina com 0 quando `/v1/models` aceita ou recusa a chave.
- **Última chave.** Um CPA com a lista vazia aceita pedidos sem chave. Se só restar a autorização a retirar, o backend troca-a por um valor aleatório `fgx-` que ninguém conhece. Um pool que já esteja aberto não é alterado (`pool_open`).
- **Credencial recusada.** O CPA bloqueia um endereço durante 30 minutos após cinco recusas. O backend envia uma credencial recusada uma só vez e espera que o ficheiro mude ou que o operador corra `check` (`management_denied`).
- **Efeito no ficheiro do pool.** Os comentários dentro da lista `api-keys` perdem-se na primeira escrita. Os restantes ficam. Um ficheiro anterior ao formato v8 é migrado pelo CPA. Uma chave escrita sem aspas que pareça um número bloqueia a escrita (`list_unsupported`).

## Limites

- **O que a autorização limita.** O pool, a máquina, a geração e o prazo. As chaves de cliente do CPA não têm limite de modelo, de quota nem de pedidos.
- **Pedidos já aceites.** A revogação impede pedidos novos, incluindo mensagens numa ligação WebSocket aberta a `/v1/responses`. Uma resposta em curso termina. O CPA não oferece um cancelamento por chave e reiniciá-lo interromperia os outros clientes.
- **Segredos Realtime.** Quem tiver a autorização pode pedir ao CPA um segredo `ek_` em `/v1/realtime/client_secrets`. Esse segredo dura até duas horas e **continua válido nas rotas Realtime depois da revogação**. Só afeta pools com uma conta que sirva Realtime. O CPA apaga-os ao reiniciar.
- **Prazo sem emissor.** O CPA não expira chaves. Com o `serve` parado, uma autorização funciona para além do prazo até à operação seguinte.
- **Ponto único.** Sem o emissor não há emissão nem renovação. A prova das chaves atuais continua. Não há réplica nem cópia de segurança automática do estado. Perder `state.json` equivale a não conhecer as autorizações emitidas: o verificador recusa-as (`cpa_grant_unrecognized`), mas as chaves `fg1-` ficam no pool até o operador as retirar. `check` indica quantas são em `fleetKeys`.
- **Gerações fechadas.** Ficam em `state.json`. Um emissor do RC55 conserva-as mas ignora-as, por isso voltar a essa versão reabre a emissão tardia.
- **Transporte até ao pool.** O CPA serve HTTP. A credencial de gestão só deve atravessar loopback ou a tailnet. O backend recusa endereços públicos.
- **Chave mestra.** Quem a tiver consegue reproduzir as chaves de todas as autorizações. Tem a mesma sensibilidade da credencial de gestão do pool.
- **Relógio.** A validade, a janela de espera e o limite por hora usam o relógio do anfitrião do emissor.
- **Revogação pelo cliente.** Um cliente só retira renovações por confirmar. Revogar a autorização atual fica com o operador.
- **TOCTOU.** O SHA-256 do backend é verificado imediatamente antes de cada execução, mas uma substituição entre a verificação e a execução não é detetada.

## Testes

```sh
unset CPA_POOL_KEY; umask 077
(cd adapters/issuer && PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v)
python3 -I -B scripts/rc32_issuer.py
CPA_BIN=/…/cli-proxy-api python3 -B -m unittest discover -s tests/cloud/rc56/cpa
```

Os testes unitários cobrem a máquina de estados com relógio falso e pool em memória, a política, a chave mestra e o TLS mútuo real em loopback: pin errado, certificado não registado e configuração do cliente pública ou partilhada. O `fleet-cpa-backend` é testado contra uma gestão simulada. Os ensaios são descritos na prova RC32 e na prova RC56 com o CPA real.
