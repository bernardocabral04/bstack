# Computação remota pelo Fleet

**Projeto por SSH na RC90**. O Mac validou o manifesto e o relatório de seis testes na Linux Box 2 depois de perder a ligação. Uma leitura independente confirmou a execução e o descarte no destino. A prova utilizou a configuração de laboratório com a CLI da RC87.1.

[Início](../README.md) · [Operação](operations.md) · [Adaptador `fleet-compute`](../adapters/compute/README.md)

O Fleet entrega um argv autorizado a uma máquina reservada e acompanha-o pelo `requestId`. O [adaptador](../adapters/compute/README.md) executa o argv no destino, independente do cliente, e responde pelo [protocolo fixo](../adapters/compute/README.md#protocolo). A escolha e a reserva da VM pertencem à CLI.

## Ensaio sem rede

Na raiz do Fleet corre os testes do adaptador. Não usam SSH, contas nem a identidade real da máquina.

```sh
cd adapters/compute
python3 -B -m unittest discover -s tests -v
```

Os testes exercitam a execução única por ID e a reconciliação após o corte do cliente. Também cobrem a perda do supervisor, o reinício, o limite de tempo, os logs limitados, a concorrência nas vagas, as identidades Anthropic e OpenAI e as respostas de erro do SSH.

Para experimentar à mão, usa a classe `TestRunner` dos testes. O transporte `local` lê a identidade real deste computador e só deve ser usado com uma política tua.

## Preparar um destino

1. **Pasta.** No destino, cria a pasta de trabalho com `mkdir -m 700` e coloca lá o que o trabalho precisa. O adaptador não cria pastas nem instala ferramentas. Se faltar `python3`, devolve `blocked/python_missing`.
2. **Chave do anfitrião.** Obtém-na pela consola da máquina ou do fornecedor, por exemplo `/etc/ssh/ssh_host_ed25519_key.pub`. Compara a impressão digital por um canal independente.
3. **Política.** Escreve `~/.config/fleet/compute.json` com modo 600 numa pasta 700, a partir do [exemplo](../adapters/compute/compute.example.json). Começa com `argv: "allowlist"` e só os comandos necessários.
4. **Identidade.** Corre `adapters/compute/fleet-compute check NOME`. A resposta mostra o `externalId` e o `bootId` observados, a ocupação e `ready`, sem executar nada. Confirma-os com uma fonte independente e fixa `externalId`, e `hostId` nos alvos cloud.
5. **Fixar o adaptador.** Fixa na CLI os resumos de `fleet-compute`, `fleet_compute.py` e `agent.py`.

## Alvos cloud

O adaptador não cria VMs, sessões nem túneis. Usa um destino cloud apenas quando o operador já tiver acesso SSH autorizado pelo fornecedor e pela política da conta. Sem esse acesso, ou sem a pasta T3 esperada, o `submit` fica `blocked`. O adaptador não tenta outro caminho.

- **Anthropic.** `identity: "anthropic"`. O utilizador SSH tem de ser o mesmo do Claude Code na VM, para o agente ler a sessão. O `externalId` e o `bootId` coincidem com os do adaptador Anthropic. Por omissão, valida o T3 em `~/.local/share/fleet/NOME-gGERAÇÃO/t3`.
- **OpenAI.** `identity: "openai"`, com o UUID da tarefa em `externalId` e `t3Base` na pasta `state` preparada pelo adaptador OpenAI. O UUID não é verificável dentro da VM. Ver [limites](../adapters/compute/README.md#limites).

## Recibos após promoção

Para uma [reserva com consulta limitada](job-authority.md#recuperação-numa-reserva-sem-permissão-de-envio), definir `argv` como `receipt-only`, sem `commands`, e fixar `externalId` e `t3Base`. Preparar os valores antes da falha. Este modo só aceita `status` com recibo. Recusa `submit`, `logs`, `check` e `resolve`. A conta do executor tem de conseguir ler o registo original e o ficheiro de identidade do T3. Os registos têm de sobreviver à perda do controlador.

A opção [`receipt-v1`](workloads.md#interrupções) exige o mesmo `receiptId` hexadecimal de 64 caracteres no pedido e no registo do executor. Na consulta, o agente verifica também o arranque, o ID e a pasta de trabalho. Um ID reaproveitado de outra execução não confirma o sucesso. O adaptador continua a aceitar registos antigos sem esta opção. Atualiza o agente de destino e todos os gestores antes de a ativar. A prova RC27 usa o adaptador real com armazenamento separado.

## Operar

- **Pedido incerto.** Chama `status` com o mesmo ID. Se responder `not_found`, mantém a reserva e verifica o destino. A [CLI](workloads.md) não repete o envio. Não uses um ID novo para o mesmo trabalho.
- **Vaga presa.** `interrupted`, `supervisor_lost` e `start_unconfirmed` mantêm a vaga. Verifica os efeitos do trabalho no destino e corre `fleet-compute resolve NOME ID GERAÇÃO`. O resultado passa a `failed/operator_resolved` e a vaga fica livre.
- **Reinício da VM.** Depois de um reinício, o `submit` com o arranque antigo devolve `boot_mismatch`. A CLI tem de voltar a verificar a máquina e enviar o `bootId` novo.
- **Estado cheio.** Em `state_full`, arquiva e retira registos antigos de `~/.local/state/fleet/compute/jobs` no destino, sem trabalhos ativos. Os IDs retirados deixam de estar protegidos contra repetição.
- **Mudar de geração.** Uma geração nova bloqueia novos `submit` das gerações anteriores. Os trabalhos já admitidos continuam e são consultados pela geração com que foram enviados.
