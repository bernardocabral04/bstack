# Substituição de uma reserva Fleet

O [adaptador de referência](standby.py) liga o [observador do Fleet](../../internal/control/protect.go) a uma vaga privada num hipervisor. O RC15 usa a porta série de microVMs Firecracker. O adaptador requer um transporte privado, uma imagem aprovada com o Fleet e um fornecedor que controle o arranque da VM. Não expõe uma interface de rede.

## Configuração do lado promovido

Na política da reserva B, conserva o gestor e a réplica passiva do par A–B. Acrescenta `protection` com duas referências a executáveis locais. Os caminhos e resumos abaixo são ilustrativos.

```json
{
  "manager": {"id": "pool", "failoverSeconds": 8},
  "replica": {"id": "pair-ab", "site": "reserve"},
  "protection": {
    "target": "firecracker",
    "path": "/opt/fleet/provision",
    "sha256": "<resumo do cliente do hipervisor>",
    "next": {
      "id": "pair-bc",
      "site": "source",
      "replaces": "pair-ab",
      "path": "/opt/fleet/copy",
      "sha256": "<resumo do transporte para C>"
    }
  }
}
```

O executável de aprovisionamento recebe um objeto JSON por stdin e devolve um por stdout. O transporte de `next` encaminha o protocolo normal de `fleet replica-io`. O operador tem de garantir que os dois canais autenticam a mesma VM. O identificador do arranque permite detetar trocas durante o procedimento. Não autentica o fornecedor.

## Contrato de aprovisionamento

O pedido contém `version: 1`, `action`, `stage`, `requestId`, `target`, `manager`, `pair`, `failoverSeconds` e `epoch`. O cliente fixa a autorização na política local. Os pedidos de configuração e ativação incluem `bootId`, o SHA-256 hexadecimal do identificador de arranque. A ativação inclui ainda `digest`, o SHA-256 da revisão inicial da réplica.

| Etapa | Prova exigida |
| --- | --- |
| `create` | O fornecedor aceita uma única VM no destino aprovado e identifica o arranque novo. |
| `configure` | A VM confirma o mesmo arranque, recusa uma base ou política existente e instala o modelo local aprovado para o gestor, o par e o prazo. |
| `activate` | A VM confirma a época e o resumo da revisão 1, inicia `fleet daemon watch --notify-ready` e aguarda `fleet-watch-ready` em stderr. A CLI só emite este sinal após a primeira leitura da réplica passiva no ciclo de eleição. |
| `lookup` | A ação consulta a etapa original com o mesmo identificador, sem criar uma máquina ou relançar o observador. |

Uma resposta válida termina com código 0, inclui `version: 1`, `status: "ok"`, `stage`, `requestId`, `manager`, `pair` e `bootId`. Só a ativação devolve o resumo da revisão em `digest` e `watching: true`. Uma resposta em falta ou divergente mantém o pedido por confirmar. A [operação](../../docs/operations.md#proteção-automática-da-reserva) explica a retoma.

## Limites do adaptador

O cliente série e o anfitrião fornecem os canais e a função de arranque. `Slot` permite uma VM, mantém os recibos em memória enquanto o anfitrião está vivo e volta a verificar o observador ao consultar uma ativação. `Receiver` usa apenas o modelo da imagem. A perda do processo que mantém os recibos pode exigir reconciliação pelo operador. Um fornecedor de produção precisa de conservar as provas fora desse processo e de impor os seus próprios limites de custo e capacidade. A integração não autoriza despesas em contas cloud.

Os testes isolados correm com `python3 -B -m unittest discover -s adapters/standby` a partir da raiz.
