# RC55 · Revogação CPA por geração

[Emissor](../adapters/issuer/README.md) · [Malha](../adapters/mesh/README.md#autorização-cpa-na-retirada) · Ensaio

**A retirada de uma máquina já não pode revogar a geração que a substituiu.** O emissor compara a geração e revoga no mesmo bloqueio do estado. A malha exige essa condição e nunca recorre à revogação pelo nome. Foi provado com processos reais e um pool sintético. A prova com CPA real está na atualização da RC56 abaixo.

Na RC56, a [malha](../adapters/mesh/README.md#autorização-cpa-na-retirada) exige também `retire-generation` para fechar uma geração antes da primeira emissão. A tabela abaixo descreve a RC55.

## O que muda

No RC54, a malha lia a geração e só depois pedia `revoke`, que recebe apenas o nome. Uma geração emitida entre os dois passos ficava revogada para sempre e a resposta era `cpa_revoke_raced`.

A malha usa agora `fleet-issuer revoke-generation DIR POOL NOME GERAÇÃO AMBIENTE`. É um comando novo, e não uma opção de `revoke`, para que um emissor antigo ou um canal que perca argumentos o recuse em vez de revogar pelo nome.

| Situação | Resposta da malha | Efeito no emissor |
| --- | --- | --- |
| A geração pedida é a registada | `ok` `cpa_revoked` | Retira todas as suas chaves |
| Pedido repetido | `ok` `cpa_revoked` | Nenhum |
| Uma geração nova é emitida antes do corte | `ok` `cpa_superseded` | A nova fica intacta. A emissão já retirou a antiga |
| Geração antiga | `ok` `cpa_superseded` | Nenhum |
| A mesma geração, noutro ambiente T3 | `blocked` `cpa_identity_mismatch` | Nenhum |
| Emissor sem o comando novo | `blocked` `cpa_issuer_unsupported` | Nenhum |
| Emissor inacessível antes do corte | `blocked` `cpa_issuer_unreachable` | Nenhum |
| Resposta perdida depois do corte | `uncertain` `cpa_revoke_unconfirmed` | Revogada. A repetição confirma |
| O pool recusa a remoção | `blocked` `cpa_keys_left` | Revogada. A remoção é repetida |

O gestor volta a pedir os cortes `blocked` e `uncertain`, como antes. O código Go não mudou.

## Para o operador

- `revoke DIR POOL NOME` mantém os argumentos, a resposta e as saídas. Continua a revogar a geração registada, seja qual for.
- As duas revogações gravam a decisão antes de falar com o pool. Dantes, uma interrupção a meio podia deixar a geração por revogar. Repetir `revoke` tenta também as remoções que falharam.
- Perante `cpa_identity_mismatch`, confirma no emissor a quem pertence o nome. Se a máquina registada deve sair, usa `revoke`. O corte pendente fecha na tentativa seguinte.

## Atualizar

O formato do estado é o mesmo e não há migração. Um `serve` em curso pode continuar enquanto o ficheiro é substituído, porque partilha o bloqueio e o estado.

1. Substitui o `fleet-issuer` no anfitrião do emissor.
2. Se `argv[0]` em `cpa.json` for um canal do operador para outra máquina, permite nele `revoke-generation` e, para a RC56, `retire-generation`, ambos com os argumentos `DIR POOL NOME GERAÇÃO AMBIENTE`. Só o segundo impede uma primeira emissão tardia para uma geração já retirada.
3. Atualiza `sha256` em `cpa.json` se `argv[0]` tiver mudado.
4. Atualiza a malha.

Se a malha for atualizada primeiro, os cortes ficam pendentes com `cpa_issuer_unsupported` e **a máquina retirada mantém o acesso CPA até a autorização expirar e o emissor a retirar**. O operador pode usar `revoke` entretanto. A malha do RC54 funciona com o emissor novo, mas conserva o defeito.

## Atualização na RC56

O backend CPA foi testado com CLIProxyAPI em laboratório e inferência real através do Work. A alteração do pool ativo ficou fora do ensaio. A revogação impede novos pedidos. Uma resposta em curso pode terminar e um segredo Realtime anterior pode continuar válido até duas horas. Se o executável de um pool deixar de corresponder ao resumo aprovado, o emissor regista a falha e prossegue com os outros pools. Um teste com dois pools e um terceiro já ausente confirmou este comportamento.

## Limites da RC55

- **CPA real.** Ainda não existe um backend para a gestão do CLIProxyAPI. A revogação real e a interrupção de uma inferência em curso continuam por provar.
- **Identidade.** O corte compara a geração e o ambiente. O pedido do gestor não traz o ID externo nem a impressão da máquina. Se o gestor nunca conheceu o ambiente, só a geração é comparada.
- **Geração nunca emitida.** `cpa_never_issued` não reserva a geração. Uma emissão atrasada para ela ainda seria aceite pelo emissor.
- **Prontidão.** `cpa-preflight` lê só a configuração, por isso `mesh ready` não deteta um emissor sem o comando novo. Confirma-o na ajuda do `fleet-issuer`.
- **Ponto único.** Sem emissor, a revogação fica pendente. A chave continua a funcionar até ser retirada ou expirar.
