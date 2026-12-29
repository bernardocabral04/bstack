# Adaptador T3 da malha · `fleet-mesh`

[Acesso integral entre ambientes](../../docs/mesh.md) · Provas P02

**Validado em Linux isolado com dois T3 v0.1.16 descartáveis.** O executável estabelece, prova, renova, revoga ou consulta **uma direção** `origem → destino` com `full-access`. O processo Go gere a matriz e chama o adaptador uma vez por direção. A admissão das máquinas foi simulada. A prova de escrita e a revogação usaram as interfaces reais. A prova com quatro T3 no Mac confirmou a renovação das 12 direções após uma nova concessão. O RC56 repetiu escrita, delegação, rotação e retirada com quatro servidores T3 v0.1.17 no mesmo Mac.

## Autorização por operação

O módulo [scoped_work.py](scoped_work.py) permite ao controlador local aceitar um desafio sintético por concessão. É uma biblioteca independente incluída na lista de ficheiros do instalador. O executável de ligações integrais mantém o contrato anterior. A repetição do RC23 usa a biblioteca diretamente.

1. O destino autentica o seu próprio T3. Mantém o cliente, segredo e operações de administração locais. Um canal de confiança externo identifica a origem. O conteúdo do pedido nunca determina a identidade autenticada.
2. Criar `Work(directory, environment, generation, operation)` numa pasta privada do destino, com o ID T3 confirmado, a geração e um ID único de 32 algarismos hexadecimais. O operador chama `grant(principal, model, challenge, expires)` com o prazo em segundos Unix, até uma hora. O diário guarda o resumo do desafio.
3. Chamar `admit(principal, challenge, launch)` com a identidade vinculada ao canal e um desafio de 16 algarismos hexadecimais minúsculos. Só o desafio pode vir do par. O destino escolhe a função de lançamento e o modelo. A função deve devolver os IDs exatos da conversa e da execução. Uma intenção sem resposta bloqueia novo envio.
4. Submeter o efeito local com `commit(thread, run, write)`. A concessão tem de continuar válida e os dois IDs têm de coincidir. O bloqueio por operação serializa a admissão e a escrita com a revogação. Limitar a duração das funções locais. Uma escrita já iniciada pode terminar antes de o corte obter o bloqueio.
5. O operador chama `revoke(status, interrupt)`. O bloqueio fica gravado antes do pedido de paragem. Confirmar o estado final por leitura independente dos mesmos IDs. Uma resposta incerta exige reconciliação. O prazo bloqueia novas admissões e escritas, mas não aciona por si só a interrupção.

Conservar o diário entre reinícios. O controlador e a pasta são de confiança e devem ficar fora do alcance dos agentes que fornecem dados. O módulo não autentica o transporte, não aceita comandos livres e não expõe os métodos de administração ao par. A aplicação que o integra é responsável por usar as verificações de escrita e por proteger as credenciais locais. Ver [testes](tests/test_scoped_work.py).

## Transporte de pedidos e revogações

O [cliente HTTPS](work_channel.py) aplica o protocolo de uma operação por sentido da fila temporária do RC23. A origem apresenta o desafio e pode revogá-lo. O destino confirma o arranque, o cancelamento ACP e o fim. O cliente Work confirma o primeiro texto e o fecho do fluxo. O Worker deduz o papel da credencial recebida e fixa o identificador por direção. Ambos os pares usam apenas ligações de saída.

O controlador usa uma tarefa independente para observar e revogar a operação enviada, enquanto executa a recebida. Cada destino consulta o diário de eventos e aplica a revogação ao par exato de IDs T3 guardado localmente. O cliente recusa redirecionamentos, operações trocadas, duplicados e transições incompatíveis. A revogação prevalece sobre uma admissão tardia. Com uma só fila, uma falha de transporte exige reconciliação manual.

Com `reserve` configurado, o cliente aceita apenas o domínio da mesma prova com o sufixo `-r` no nome do serviço. Perante indisponibilidade, confirma o papel e o ensaio e passa a usar a reserva. A promoção impede a antiga principal de confirmar operações. O cliente pode repetir o mesmo evento identificado. Erros de autenticação ou de validação TLS interrompem a operação.

O [coordenador](transport_manager.py) recupera as intenções e os recibos no disco local sob bloqueio exclusivo. O supervisor do RC24 mantém o cliente Work separado e reinicia o coordenador sem repetir as inferências. Ver prova, dependências e limites.

No RC25, `claim` reserva uma tentativa no disco antes de submeter o pedido. `recover_client` exige prova de saída do processo original, a identidade exata de ambas as operações, as confirmações de atividade e os marcadores de primeiro texto. O cliente novo regista as interrupções, aguarda os dois cancelamentos ACP e volta a aceitar pedidos distintos. As respostas parciais não são retomadas. Um estado incerto impede o reenvio.

No RC26, a [reserva](transport_standby.py) observa o prazo no relógio da fila. Só assume após o primeiro texto dos dois pedidos e a expiração do pulso. Recupera as referências aos pedidos interrompidos sem voltar a chamar os modelos e exige igualdade dos dez eventos antes de publicar os fechos na nova autoridade. É um percurso de laboratório com um único sucessor pré-autorizado. O instalador inclui o módulo mas o serviço normal ainda não o ativa.

O instalador inclui a biblioteca. A prova continua separada da gestão habitual dos vínculos integrais e não instala serviços permanentes.

## Contrato

```sh
printf '%s' "$pedido" | adapters/mesh/fleet-mesh
```

O stdin recebe um objeto JSON com exatamente estes campos. Campos a mais, tipos errados, `generation` booleana ou origem igual ao destino devolvem `failed`.

```json
{"version": 1, "action": "link", "requestId": "r-0001",
 "source":      {"name": "anthropic-a", "generation": 3, "provider": "anthropic",
                 "externalId": "vm-a", "environmentId": "env-a", "port": 3773},
 "destination": {"name": "openai-b", "generation": 1, "provider": "openai",
                 "externalId": "vm-b", "environmentId": "env-b", "port": 3773},
 "scope": "full-access"}
```

O stdout recebe uma linha com um objeto JSON, sempre com código de saída 0. O `stderr` fica vazio. Erros internos devolvem `failed` com `internal_error`, sem detalhe.

```json
{"version": 1, "status": "ok", "reason": "linked", "verified": true, "expiresAt": "2027-01-18T10:00:00Z"}
```

`verified` só é `true` com `status: ok`. `expiresAt` é o menor valor entre a validade do vínculo no T3 e a validade da concessão.

| Ação | Faz | `verified: true` quando |
| --- | --- | --- |
| `link` | Exige MCP nos dois lados, cria o vínculo em falta e prova a escrita. Se a primeira prova falhar, tenta revogar a sessão criada | A prova passou |
| `verify` | Confirma o vínculo na origem e corre a prova | A prova passou |
| `renew` | Substitui a sessão de um vínculo ativo por uma nova, sob a concessão existente, e corta a anterior | A sessão antiga desapareceu do destino e a prova passou |
| `revoke` | Revoga a sessão no destino, interrompe os turnos atribuídos e desfaz o vínculo na origem | A sessão desapareceu e não há turnos abrangidos por confirmar |
| `lookup` | Lê o vínculo na origem sem alterar nada | Nunca. Uma listagem não prova acesso |
| `preflight` | Verifica nos ficheiros se a direção pode ser ligada, renovada e cortada sem a origem. Não contacta nenhum T3 | Nunca. `ok` com `preflight_ready` só confirma as condições declaradas |

Há também duas ações por máquina, descritas em [Autorização CPA na retirada](#autorização-cpa-na-retirada).

### Razões

| Estado | Razões |
| --- | --- |
| `ok` | `linked`, `already_linked`, `renewed`, `linked_unverified`, `verified`, `verified_untracked_session`, `revoked`, `revoked_source_offline`, `revoked_source_unconfirmed`, `revoked_work_finished`, `preflight_ready`, `not_linked`, `access_mismatch`, `link_expired`, `link_unreachable`, `expiry_unknown`, `link_duplicated` |
| `blocked` | `policy_missing`, `policy_insecure`, `policy_invalid`, `environments_missing`, `environments_invalid`, `state_invalid`, `unknown_environment`, `identity_mismatch`, `generation_mismatch`, `no_grant`, `grant_expired`, `grant_not_yet_valid`, `direction_revoked`, `identity_unconfirmable`, `link_url_missing`, `proof_interface_missing`, `untracked_session`, `token_unavailable`, `client_rejected`, `existing_link_mismatch`, `existing_link_stale`, `link_without_grant`, `link_generation_mismatch`, `grant_limits_renewal`, `renewal_pending`, `cancellation_unconfirmed`, `cancellation_evidence_missing`, `control_path_undeclared`, `control_path_through_source` |
| `failed` | `invalid_request`, `unsupported_version`, `unsupported_scope`, `same_environment`, `source_unreachable`, `destination_unreachable`, `link_failed`, `not_linked`, `access_mismatch`, `link_expired`, `link_unreachable`, `expiry_unknown`, `link_duplicated`, `capability_denied`, `link_rejected`, `access_insufficient`, `destination_unavailable`, `client_rejected`, `remote_error`, `wrong_destination`, `proof_mismatch`, `proof_unreachable`, `rotation_failed`, `busy`, `unsafe_argument`, `internal_error` |
| `uncertain` | `link_unconfirmed`, `session_unidentified`, `proof_interrupted`, `proof_unexpected`, `cleanup_failed`, `unexpected_cli_output`, `old_session_unrevoked` |

`lookup` devolve `ok` quando a consulta funcionou. A razão indica o estado observado. Um vínculo sem concessão válida devolve `blocked` com `link_without_grant`, para o pai o revogar.

## Configuração privada

Fica em `$FLEET_MESH_HOME` ou, por omissão, em `~/.config/fleet/mesh`. O driver Go só passa `HOME` e `PATH`, por isso usa a pasta por omissão. O adaptador bloqueia com `policy_insecure` se a pasta ou os ficheiros pertencerem a outro utilizador, forem ligações simbólicas, tiverem permissões para grupo ou outros, ou estiverem dentro de um repositório Git. Use `0700` na pasta e `0600` nos ficheiros. Nenhum ficheiro guarda códigos de emparelhamento ou tokens.

| Ficheiro | Quem escreve | Conteúdo |
| --- | --- | --- |
| `policy.json` | Operador | Concessões dirigidas com identidades completas |
| `environments.json` | Operador | Como chegar à CLI e ao MCP de cada ambiente |
| `state.json` | Adaptador | Sessão criada no destino por direção, revogações e diário de renovações, com hora |
| `state.lock`, `locks/` | Adaptador | Exclusão entre chamadas que tocam o mesmo ambiente |

### `policy.json`

Cada concessão autoriza uma direção. A origem e o destino têm de coincidir com o pedido nos seis campos `name`, `generation`, `provider`, `externalId`, `environmentId` e `port`. O nome sozinho nunca chega. Uma concessão inválida bloqueia a política inteira. `revoke` não exige concessão, mas exige identidades exatas em `environments.json`.

```json
{"version": 1, "grants": [
  {"id": "g-2026-12-19-a-b", "scope": "full-access",
   "issuedAt": "2026-12-19T10:00:00Z", "expiresAt": "2027-01-18T10:00:00Z",
   "source":      {"name": "anthropic-a", "generation": 3, "provider": "anthropic",
                   "externalId": "vm-a", "environmentId": "env-a", "port": 3773},
   "destination": {"name": "openai-b", "generation": 1, "provider": "openai",
                   "externalId": "vm-b", "environmentId": "env-b", "port": 3773}}
]}
```

**Validade da sessão.** Cada concessão pode trazer `sessionSeconds`, inteiro entre 600 e 7 776 000. Limita a idade da sessão T3 da direção dentro da concessão. O `expiresAt` devolvido passa a ser o menor entre a validade do vínculo no T3, a da concessão e o início da sessão mais este limite. O início fica em `state.json` como `sessionStartedAt`, registado antes do código de emparelhamento. Sem início legível, a sessão conta como terminada. Uma sessão que passou o limite devolve `link_expired` em `verify`, `renew` e `lookup`, e `existing_link_stale` em `link`. Recuperá-la exige revogar e uma concessão posterior. Assim, uma concessão longa permite ao Fleet renovar sozinho várias vezes sem que nenhuma sessão viva mais do que o limite. Valores fora do intervalo, `null` ou de outro tipo invalidam a política.

Depois de um `revoke`, a mesma direção fica bloqueada com `direction_revoked` até existir uma concessão com `issuedAt` posterior à revogação. O regresso de uma geração revogada não recupera o acesso sem nova decisão do operador. A política só muda por mão do operador. O adaptador não a escreve.

### `environments.json`

```json
{"version": 1, "environments": [
  {"identity": {"name": "anthropic-a", "generation": 3, "provider": "anthropic",
                "externalId": "vm-a", "environmentId": "env-a", "port": 3773},
   "t3": {"argv": ["/home/fleet/.t3/bin/t3"], "baseDir": "/home/fleet/.t3"},
   "linkUrl": "http://100.64.0.10:3773",
   "environmentIdFile": "/home/fleet/.t3/userdata/environment-id",
   "mcp": {"url": "http://127.0.0.1:3773/mcp",
           "tokenCommand": ["/usr/local/bin/fleet-token", "env-a"]}}
]}
```

| Campo | Obrigatório | Uso |
| --- | --- | --- |
| `t3.argv` | Sim | Prefixo para chamar a CLI do T3 desse ambiente. O adaptador acrescenta os argumentos e `--base-dir` |
| `t3.baseDir` | Para consulta local | Diretório do T3 de destino que contém `userdata` |
| `runIndexCommand` | Para consultar um destino sem acesso local à base | Comando fixo do operador que executa `fleet-mesh --run-index /caminho/do/t3` no destino |
| `controlVia` | Para `preflight` | IDs dos ambientes que o gestor atravessa para chegar a este. `[]` significa acesso direto. Se o gestor correr num participante, esse ID entra em todas as listas |
| `forceStopOnRevoke` | Não, por omissão `false` | Autoriza a paragem forçada do agente pelo T3 neste destino se a interrupção normal falhar |
| `linkUrl` | Para `link` no destino | Endereço que a origem usa. A porta tem de ser igual a `identity.port` |
| `environmentIdFile` | Um dos dois | Ficheiro local com o ID do ambiente, como o T3 guarda em `userdata/environment-id` |
| `mcp` | Um dos dois. Para provar, nos dois lados | Endpoint MCP e comando local que imprime um bearer token. O token fica em memória |

Antes de mexer num ambiente, o adaptador confirma o ID pelo ficheiro ou por `t3_environment_read`. Sem nenhum dos dois devolve `identity_unconfirmable`.

## Comandos T3 usados

Os nomes e as flags vêm da ajuda do T3 v0.1.16, funcionam na v0.1.17, e de tests/mesh/mesh.py. Cada comando recebe `--base-dir` do ambiente. Todos os argumentos variáveis passam por uma lista restrita de caracteres. O código de emparelhamento segue só pelo stdin.

| Passo | Ambiente | Comando |
| --- | --- | --- |
| Estado do vínculo | Origem | `t3 environment list --json` |
| Sessões antes e depois | Destino | `t3 auth session list --json` |
| Código de uso único | Destino | `t3 auth pairing create --ttl 2m --label fleet-mesh --json` |
| Vínculo | Origem | `t3 environment link --from - --access full-access`, com `<linkUrl> <código>` no stdin |
| Código não usado | Destino | `t3 auth pairing revoke <id>`, se a ligação falhar |
| Corte no destino | Destino | `t3 auth session revoke <sessionId>` |
| Limpeza na origem | Origem | `t3 environment unlink <environmentId>` |
| Remover o projeto de prova | Destino | `t3 project remove <projectId> --force` |

**Prova.** A CLI não cria projetos noutro ambiente. A prova usa o MCP, como as provas P02. A origem lê `t3_environment_read` com o ID do destino e cria um projeto com nome aleatório por `t3_project_create`. O destino lê o mesmo projeto no seu MCP e a origem relê-o remotamente. Título e `workspaceRoot` têm de coincidir. Abaixo de `full-access`, o T3 recusa a criação com `capability_denied`, por isso o sucesso prova o sentido e o nível de acesso. A seguir o adaptador remove o projeto. Se a remoção falhar devolve `uncertain` com `cleanup_failed`.

## Cancelamento na revogação

1. O Fleet regista a intenção, revoga as sessões da direção no destino e confirma que desapareceram. Inclui as sessões anteriores conservadas durante as rotações. Uma rotação bem-sucedida, por si só, preserva o trabalho.
2. O adaptador verifica `userdata/environment-id` e consulta as projeções de conversas e execuções do T3 em `userdata/statev2.sqlite`, com o formato visto nas versões 0.1.16 e 0.1.17, em modo de leitura. No lançamento inicial exige a sessão em `linkOrigin.sessionId`, o primeiro ordinal e a correspondência da mensagem com a conversa. Num `thread-send`, identifica a sessão do próprio pedido em `userMessageId`. Outro cliente pode continuar a mesma conversa. Um formato desconhecido numa conversa abrangida bloqueia a confirmação. O T3 0.1.17 retoma sozinho um turno cortado por um reinício ou pela saída do agente, numa execução nova com uma mensagem sua. O adaptador segue `restartContinuationOfRunId` até à execução original e usa o autor desta. Uma retoma ainda na fila `orchestration_v2_effect_outbox`, ou sem execução original, bloqueia a confirmação.
3. Para cada execução atribuída, guarda um resumo do par de IDs no diário privado e confirma a identidade do MCP de controlo no destino. Envia `t3_thread_interrupt` com `threadId`, `runId` e `stop=true`. Após 1,5 s, só com `forceStopOnRevoke: true`, pede `t3_thread_force_stop` para os pares que ainda estão ativos e espera até mais 4 s. Os tempos excluem chamadas bloqueadas. A paragem forçada pode terminar o processo do agente. Só a autorizes em destinos onde esse efeito seja aceitável.
4. Volta a consultar a projeção. Exige `interrupted` ou `cancelled` para registar cancelamento. Se o trabalho já terminou por outro motivo, o corte devolve `revoked_work_finished` e a CLI emite um aviso. A origem é desligada do destino se estiver acessível. Com a origem desligada, `revoked_source_offline` confirma o corte no destino. Se ela responder mas recusar desligar-se, apresentar outra identidade ou rejeitar o operador, a razão é `revoked_source_unconfirmed`. **Depois de confirmado no destino, nada do que a origem responda anula o corte.** A entrada local antiga pode precisar de limpeza quando regressar.

`revoke` também funciona com `policy.json` em falta ou inválido. Uma política estragada não mantém acessos.

**Se faltar prova**, a resposta é `blocked` com `cancellation_unconfirmed`. A CLI marca a direção sem verificação e com `cancellationPending`, tenta os outros cortes e suspende a remoção antes de destruir o destino. Confirma o acesso ao índice e ao MCP de controlo, depois usa `fleet operation resume ID`. A retoma volta a verificar os turnos e só pede paragem aos que estão ativos. Enquanto a confirmação estiver pendente, nem uma nova concessão permite religar. Uma sessão desconhecida ou um destino inacessível durante o corte também ficam pendentes com esta resposta. `state.json` guarda a causa em `unconfirmed`. O corte pode ser repetido sem outros efeitos.

**Leitura no destino.** Com `runIndexCommand`, o operador fixa o executável, o transporte autenticado e o diretório no destino. Esse comando é parte da política de confiança. Por exemplo, um programa local que executa o leitor por SSH com a chave do anfitrião fixada. O leitor recebe o ID do ambiente, sessões e resumos por stdin. Devolve os pares de IDs ativos selecionados e os estados terminais dos resumos pedidos. Cada resposta inclui um valor aleatório do pedido para rejeitar respostas antigas. Não envia mensagens das conversas, códigos de acesso ou tokens. Uma falha do leitor impede a confirmação e não há recurso silencioso à base local.

## Autorização CPA na retirada

Quando uma geração sai da frota, o gestor retira-lhe também a [autorização CPA](../../docs/renewal.md). A ação `cpa-revoke` pede-o ao [emissor](../issuer/README.md) e nunca contacta a máquina retirada. `cpa-preflight` verifica só a configuração. O pedido tem exatamente estes campos:

```json
{"version": 1, "action": "cpa-revoke", "requestId": "cut-0001", "name": "worker-03", "generation": 2,
 "environmentId": "env-a", "cpa": "work"}
```

O operador descreve o emissor em `cpa.json`, com `0600`, na mesma pasta privada:

```json
{"version": 1, "pools": {"work": {
  "argv": ["/opt/fleet/fleet-issuer"], "sha256": "<sha256 de argv[0]>",
  "directory": "/home/fleet/issuer", "controlVia": []}}}
```

`argv` recebe `show DIR`, `revoke-generation DIR POOL NOME GERAÇÃO AMBIENTE` e `retire-generation DIR POOL NOME GERAÇÃO AMBIENTE`. O ambiente é `-` se o gestor nunca o conheceu. O adaptador nunca usa `revoke`, que só recebe o nome. Se o emissor estiver noutra máquina, `argv[0]` é um programa do operador que os executa lá por um canal autenticado. `controlVia` tem o mesmo significado que em `environments.json`.

| Resposta | Significado |
| --- | --- |
| `ok` `cpa_revoked` | A geração está revogada e o emissor já não tem chaves dela no pool |
| `ok` `cpa_superseded` | O emissor serve uma geração mais recente sem chaves antigas |
| `ok` `cpa_retired` | O emissor confirmou a retirada da geração sem emissão anterior e impede uma emissão tardia |
| `blocked` `cpa_keys_left` | O pool ainda pode aceitar uma chave. O emissor volta a tentar em cada operação |
| `blocked` `cpa_issuer_unreachable`, `cpa_issuer_not_approved`, `cpa_pool_unknown`, `cpa_config_missing`, `cpa_config_invalid` | Nada foi pedido |
| `uncertain` `cpa_revoke_unconfirmed` | O pedido saiu, mas falta a leitura que o confirma |
| `blocked` `cpa_issuer_unsupported` | O emissor ou o canal não conhece o comando de revogação ou de retirada. Nada foi revogado. [Atualiza-o](../../docs/rc55-issuer.md#atualizar) |
| `blocked` `cpa_identity_mismatch` | A mesma geração está registada com outro ambiente. Nada foi revogado e o operador decide |

## Renovação

O Go envia `renew` com os mesmos campos que `link` e um `requestId` próprio, antes de `expiresAt`. Em caso de sucesso recebe `ok`, `renewed`, `verified: true` e o novo `expiresAt`.

**Aprovação.** A renovação usa só o que já está autorizado. Exige uma concessão em `policy.json` que coincida nos seis campos das duas identidades, incluindo as gerações, que já esteja em vigor, que ainda tenha mais de um minuto de validade e que tenha sido emitida depois da última revogação dessa direção. O adaptador não escreve a política. `expiresAt` nunca passa a validade da concessão.

**Renovação autónoma.** Com `sessionSeconds`, o `expiresAt` atual fica antes do fim da concessão e a rotação estende-o. O `fleet daemon start` agenda a renovação quando falta menos de um quarto do intervalo desde a última verificação, com uma janela de dois a cinco minutos, e revoga a direção que chegar a um minuto do fim. Sem `sessionSeconds`, o vínculo T3 de 30 dias ultrapassa normalmente a concessão e a renovação devolve `grant_limits_renewal` até o operador emitir uma concessão nova, como no RC21.

**Só renova o que existe.** Sem vínculo devolve `failed` com `not_linked`. Um vínculo expirado devolve `failed` com `link_expired`. Para recuperar, o pai revoga e volta a ligar com uma concessão emitida depois da revogação. Um vínculo sem sessão registada devolve `blocked` com `untracked_session`. Uma sessão que passou `sessionSeconds` devolve `failed` com `link_expired`. Se a concessão acabar antes do `expiresAt` atual, devolve `blocked` com `grant_limits_renewal`, porque renovar não prolongaria nada.

**Rotação.** Por ordem:

1. Anota no diário a sessão antiga e as sessões presentes no destino.
2. Cria um código de uso único no destino.
3. Desfaz o vínculo na origem e confirma que desapareceu. O T3 guarda um vínculo por destino.
4. Liga de novo com o código e identifica a sessão nova pela diferença.
5. Revoga a sessão antiga no destino e confirma a ausência.
6. Corre a prova de escrita.

Entre os passos 3 e 4 a origem fica alguns segundos sem vínculo para esse destino.

**Falhas.**

| Situação | Resultado | Estado em que fica |
| --- | --- | --- |
| A origem não desfaz o vínculo | `failed`, `rotation_failed` | Vínculo e sessão antigos intactos. Código revogado |
| A nova ligação falha | `failed`, `link_failed` | Direção sem vínculo e sessão antiga cortada, mas não revogada. `link` volta a funcionar com a mesma concessão |
| Resposta perdida a meio | `uncertain`, `link_unconfirmed` ou `session_unidentified` | Diário pendente. `link` devolve `blocked` com `renewal_pending` |
| A sessão antiga não sai | `uncertain`, `old_session_unrevoked` | Diário pendente com as duas sessões |
| A prova recusa o acesso (`capability_denied`, `access_insufficient`, `wrong_destination`, `proof_mismatch`) | A razão da prova | Direção revogada, como num primeiro `link` que falha a prova |
| Outra falha da prova | A razão da prova | Rotação feita, prova pendente |

**Reconciliação idempotente.** Um `renew` seguinte, com qualquer `requestId`, conclui primeiro a rotação pendente a partir do que a origem e o destino mostram, sem criar outra. Se nada mudou, recomeça do zero. Repetir um `requestId` já concluído volta a correr a prova e devolve o mesmo resultado, sem nova rotação. Um `requestId` novo depois de uma renovação concluída roda outra vez. Em caso de dúvida, repita o mesmo `requestId`.

**Revogação durante a renovação.** `revoke` e `renew` da mesma direção correm em série pelos bloqueios. Um `revoke` com diário pendente corta a sessão antiga, a nova e o código por usar. Se a sessão nova ainda não estiver registada, corta-a quando é a única sessão nova sem dono no destino. Se houver mais do que uma, o corte fica pendente com `cancellation_unconfirmed` e a causa `destination_unconfirmed`. Depois de qualquer revogação, `renew` devolve `blocked` com `direction_revoked`.

**Remoção.** Uma máquina retirada de `environments.json` bloqueia com `unknown_environment`. Uma máquina recriada com outra geração bloqueia com `generation_mismatch` nos dois sentidos, sem tocar nas sessões antigas. Revogue antes de retirar, porque `revoke` também exige a identidade exata em `environments.json`.

## Concorrência

Cada chamada bloqueia os dois ambientes envolvidos, por ordem fixa. Direções que partilham um ambiente correm em série. Pares disjuntos correm em paralelo. O bloqueio é local à pasta privada. Todas as chamadas para a mesma frota devem usar a mesma `FLEET_MESH_HOME` na mesma máquina.

A sessão do vínculo é identificada pela diferença entre as listas de sessões do destino. Se aparecer mais de uma, por exemplo por outro cliente fora do adaptador, o resultado é `uncertain` com `session_unidentified` e o pai deve revogar e repetir.

## Limites e interfaces em falta

- **Código de emparelhamento.** Os formatos JSON de `environment list` e `auth session list` vêm das provas P02. O campo `id` de `auth pairing create --json` não foi observado. Sem ele, um código não usado expira pelo TTL de 2 minutos.
- **Token MCP.** As provas P02 obtiveram o token por OAuth com código de emparelhamento. Falta confirmar se `/mcp` aceita tokens de `t3 auth session issue`. Até lá, `tokenCommand` é uma interface do operador e, sem ela, `verify` devolve `blocked` com `proof_interface_missing`.
- **Marcador residual.** `t3 project remove --force` retira o projeto e as suas threads. A remoção da pasta do projeto no destino não está confirmada. O `README.md` com o marcador pode ficar.
- **Renovação.** O RC21 confirmou a rotação local após nova concessão. A renovação autónoma com `sessionSeconds` tem testes offline e uma prova com o Fleet instalado. O adaptador corta a sessão antiga explicitamente. O Fleet calcula a janela de renovação desde a última verificação. A janela mínima de dois minutos reserva um minuto para a rotação mesmo após uma verificação tardia.
- **Pausa na renovação.** Durante a rotação a origem fica alguns segundos sem vínculo. Não está provado o que acontece a threads remotas em curso nesse intervalo.
- **Validade do vínculo.** O T3 fixa a validade do vínculo. O adaptador não a escolhe. Se for maior do que a da concessão, o pai tem de revogar quando a concessão acabar.
- **Sessão sem dono.** Depois de uma interrupção, a sessão nova é identificada por exclusão. Se outro cliente, fora do adaptador, criar uma sessão no destino nesse intervalo, o resultado fica `uncertain`. Um `revoke` nesse caso pode cortar a sessão errada quando houver exatamente uma.
- **Trabalho ativo.** O RC22 cobriu lançamentos e continuações via MCP. No RC23 o cliente de teste fechou os dois fluxos Work antes da conclusão. O Fleet confirma estados T3. Não reverte efeitos externos já emitidos nem garante o fim de subprocessos independentes, delegações noutro ambiente ou inferência no fornecedor.
- **Ambientes remotos.** O RC34 provou um destino noutra máquina pela [ligação persistente](../../docs/mesh.md#integrar-no-gestor-fleet), com `t3.argv`, `runIndexCommand` e MCP a atravessá-la e sem `baseDir`. Um prefixo como `ssh -T host t3` continua sem testes. `environmentIdFile` só funciona localmente.
- **Turnos retomados pelo T3.** A leitura depende de tabelas internas do T3, sem contrato público. Se a fila de retomas não existir, o corte fica por confirmar. Só a versão 0.1.17 foi verificada. Com `runIndexCommand`, a leitura corre no destino: atualiza o `fleet-mesh` também nessa máquina, porque uma cópia anterior continua a ignorar turnos retomados. Em `scoped_work.py`, `revoke` consulta apenas a execução original e pode responder `cancelled` com uma retoma ativa. `commit` continua a recusar a escrita.
- **Saltos e delegação circular** ficam fora do adaptador.

## Testes

Correm offline com uma CLI T3 sintética e servidores MCP sintéticos em loopback.

```sh
cd adapters/mesh && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
```

Cobrem validação do pedido, permissões da pasta privada, identidade exata campo a campo, concessões dirigidas e com prazo, vínculo e prova, recusa `capability_denied`, revogação com cada lado desligado, independência dos dois sentidos e duas ligações simultâneas ao mesmo destino sem troca de sessões.

`tests/test_cancel.py` cobre a atribuição dos turnos, incluindo os que o T3 retomou, está para retomar ou deixou sem origem.

`tests/test_independence.py` cobre os cortes que não dependem da máquina cortada: origem que recusa, mente ou desaparece, destino que regressa, política estragada, `preflight` e a revogação CPA com um emissor sintético.

`tests/test_renew.py` cobre a renovação. Usa quatro identidades e as doze direções, com rotação de todas, extensão da validade, sessões antigas cortadas mesmo quando o T3 não as termina e a política intacta. Cobre também vínculo e concessão expirados, `grant_limits_renewal`, revogação de uma direção com o sentido inverso renovável, remoção de uma máquina e mudança de geração. A classe `SessionLimit` cobre `sessionSeconds`: validação, `expiresAt` limitado, duas rondas de renovação das doze direções sem escrever a política, sessão expirada que não volta, início em falta e concessão que continua a limitar. Testa repetição do mesmo `requestId`, resposta perdida a meio, interrupção antes do corte, falha transitória da prova, `revoke` a meio e em simultâneo com `renew`, recusa da prova depois da rotação, origem que não desfaz o vínculo e nova ligação recusada.
