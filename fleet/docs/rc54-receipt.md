# RC54 · Recuperar um bilhete sem o processo que o detém

**Estado.** Implementado e testado em loopback, com o CLI real e sem contas, túneis ou VM. Falta o ensaio na Anthropic. O percurso é opcional e só se aplica a execuções novas.

O RC53 recupera uma resposta perdida enquanto o processo que reservou o bilhete está vivo. O RC54 trata a morte desse processo depois da reserva e antes do consumo, e também as entregas em que nunca chegou a haver bilhete.

## Ativar

Acrescentar `cancelOrphan: true` a `receiptRecovery`, com `onReservationLoss` definido e `recoverStop`, `authorityReceipt` e `secondaryClose` ativos. Sem esta chave, o protocolo e a configuração enviada às máquinas são os do RC53.

`onReservationLoss` continua a decidir o que faz um detentor **vivo**. Sem detentor, a única decisão possível é cancelar. O bilhete não é recuperado nem passa para outro processo.

## O que acontece em cada corte

| Situação | Decisão do árbitro | Fecho |
| --- | --- | --- |
| `run` recusado, sem bilhete | Grava uma linha cancelada e sem dono. Uma reserva atrasada é recusada | Autónomo. `reservationCommitted: false` |
| Morte da origem, da reserva ou do árbitro com o bilhete em `reserved` | Cancela a reserva original | Autónomo. `reservationCommitted: true` |
| Resposta a `consume` perdida, ou morte da reserva depois do consumo | Mantém `spent` e sela uma quarentena | Bloqueado. Sem reenvio, paragem ou arquivo |
| Morte do árbitro depois do consumo, entre pedidos | O sucessor termina a reconciliação original | Normal, com recibo |
| Árbitro inacessível, ou cancelamento sem confirmação da VM | Nenhuma decisão nova | Bloqueado |

Fechar significa parar o T3 da geração, receber a confirmação autenticada e arquivar. O campo `release` continua `unproven`.

## Como funciona

1. Antes de transferir a réplica, a origem envia a identidade pública da geração. A reserva guarda-a em `withdrawal-private` com as chaves do canal da VM e uma chave que só permite pedir o cancelamento. Não guarda o bilhete nem as chaves de admissão.
2. Se o processo da reserva terminar sem ter fechado a geração, o supervisor lança uma única vez o papel `withdraw`. Perder o SSH, ou 120 segundos de silêncio da origem antes do consumo, tem o mesmo efeito.
3. Esse papel pede ao [árbitro](../scripts/receipt/node.py) a retirada da reserva original. A [transição](../adapters/authority/fleet-authority) é uma só transação SQLite, disputada com `reserve` e `consume`. Repetir o pedido devolve a mesma auditoria.
4. O árbitro assina a ordem de cancelamento já aceite pela VM no RC53. O formato do `guest42` não mudou. Se a resposta HTTP se perder, a VM pode receber a mesma ordem com um novo desafio, dentro dos 50 segundos originais.
5. Se o árbitro morrer por sinal, o supervisor lança um sucessor com a mesma porta e as mesmas chaves. O sucessor recusa `reserve` e `consume`. Se a auditoria já existir, só a volta a servir.

`arbiter-private` e `withdrawal-private` têm modo 0600 e são apagados no fim. O primeiro contém as chaves de admissão, que antes só ficavam em disco até à leitura de `settings`.

## Operar

- **Motivo da recusa.** Sempre que a entrega falha, incluindo nas políticas anteriores, a origem grava `refusal` antes de sinalizar `dispatch_unconfirmed`. `run`, `status` e `close` mostram-no com a etapa e códigos curtos, sem texto de erros. O CLI usa `busy` para vários impedimentos, por isso acrescentamos `observation_expired` quando a observação passou dos cinco minutos.
- **Entrega falhada.** Com `cancelOrphan`, `fleet provision run RUN` lê logo a decisão e fecha se o cancelamento estiver provado.
- **Desistir antes da entrega.** `fleet provision close RUN` cancela uma geração com o canal aberto e impede entregas posteriores com o mesmo `RUN`. Serve, por exemplo, para `verification_expired`.
- **`quarantined`.** Consultar a sessão original. `dispatchAcknowledged` indica se a origem recebeu a autorização de envio. `false` não prova que o trabalho não correu. Não apagar marcas nem criar outro pedido para a mesma tarefa.

`orphanScenario` injeta um corte por execução, só no laboratório: `source`, `reserve`, `authority` ou `consume-reply`.

## Preparação lenta da réplica

A reserva lia a réplica do socket byte a byte. Em loopback no Mac, a instalação do binário demorou 24,1 s, perto do limite de 25 s do pedido. Com leitura em buffer demorou 0,08 s. Isto gastava parte da validade da observação e pode ter contribuído para a expiração do RC53. Não o confirmámos nas Linux Boxes. A correção aplica-se a todas as políticas.

## Testes

Em 24 de dezembro de 2026, no Mac, passaram 16 ensaios em loopback, 14 testes de transições, política e motivos, e os 94 testes dos RC42 a RC53.

Na Linux Box 2 repetimos os 16 ensaios e os 14 testes com a RC54.2 e as fontes congeladas da distribuição. Os 30 passaram em 220,755 segundos. Os dois testes separados de fecho da porta também passaram. A origem e a reserva partilhavam o mesmo sistema em cada ensaio.

- **Cortes.** SIGKILL à origem, à reserva e ao árbitro com o bilhete reservado, ao árbitro em quatro etapas do cancelamento e depois do envio, e à reserva depois do efeito. Também a perda da resposta a `consume`, da ordem de cancelamento e da ligação, uma origem calada e outra congelada que retoma tarde.
- **Efeitos.** Zero trabalhos nos cancelamentos e na perda da resposta a `consume`. Um único trabalho nos ensaios com envio. A VM parou uma vez em cada cancelamento e nenhuma vez em quarentena.
- **Recusas.** Chaves trocadas, identidade, geração ou bilhete divergentes, consumo atrasado, segunda entrega e 15 alterações às provas de cancelamento e de quarentena.

```sh
cd tests/cloud/rc54/receipt
python3 -B -m unittest test_policy
~/.agents/bin/agent-home fleet run --suite -- python3 -B -m unittest test_loopback
```

O laboratório arranca as árvores de processos distribuídas em duas pastas privadas, com SQLite, sockets, SIGKILL e o binário Go compilado do checkout. `FLEET_RC54_BIN` permite indicar outro binário. São substituídos o SSH, o `systemd`, o Tailscale, o túnel, o fornecedor e, na VM, o `curl`, a verificação de identidade e a paragem do T3.

## Limites

- Falta provar o percurso com uma VM, túneis e as Linux Boxes. O árbitro em `launchd` também não foi exercitado com `cancelOrphan`.
- A recuperação depende dos supervisores. A perda de uma máquina inteira ou do supervisor deixa a geração bloqueada.
- Cada papel tem uma única substituição. Uma segunda morte bloqueia o fecho.
- Se a origem morrer entre gravar `delivery` e enviar a identidade, é preciso voltar a correr `run` ou `close` enquanto a VM escuta o canal, até 750 segundos.
- A VM só aceita o cancelamento pela via principal. Sem esse túnel, a decisão fica gravada e o arquivo bloqueado.
- A quarentena não recolhe um resultado que exista na VM.
- Continua a haver uma única tarefa autorizada, `git-roundtrip-v1`, e só para o perfil `pilot` na Anthropic.
