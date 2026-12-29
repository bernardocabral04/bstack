# Cópias independentes do estado de gestão

[Início](../README.md) · [Operação](operations.md) · [Réplica do inventário](operations.md#réplica-do-inventário)

A [réplica](operations.md#réplica-do-inventário) protege contra a perda de uma autoridade. Uma cópia independente cobre a perda simultânea da origem e da reserva. É um documento selado num SQLite privado, guardado pelo operador fora das duas máquinas. Restaurá-la nunca reativa a frota diretamente. O resultado fica em quarentena até uma libertação explícita.

Os exemplos assumem a forma `fleet checkpoint AÇÃO CAMINHO`. Confirma a sintaxe com `fleet --help`. As ações são `save`, `verify`, `restore` e `release`.

## Preparar o destino

1. Cria um diretório dedicado com `mkdir -m 700` num disco e numa máquina diferentes da origem e da reserva. O Fleet nunca cria este diretório. A sua existência com permissões 0700, do mesmo utilizador e sem ligações simbólicas é a aprovação do destino.
2. Usa um caminho absoluto e canónico, fora de `~/.local/state/fleet`. O Fleet recusa um caminho dentro da árvore de estado do próprio motor.
3. Mantém duas cópias em suportes distintos, cada uma no seu ficheiro. Não uses um volume de rede nem sincronização automática de ficheiros. Não copies o ficheiro SQLite à mão para outro anfitrião.

## Guardar

Corre `save` numa autoridade ou numa reserva. Todas as cópias de um par usam a mesma imagem, por isso a origem e a reserva produzem o mesmo resumo para a mesma revisão. O resumo coincide com o `digest` de `fleet replica status --json` na reserva.

- Uma revisão por confirmar ou uma substituição de reserva em curso devolvem `operation_in_progress`. Usa `fleet replica sync` ou espera pelo fim da substituição e repete.
- Guardar o mesmo estado não reescreve o ficheiro. A resposta indica `saved: false` e mantém a sequência.
- Cada nova cópia tem de continuar a anterior. As operações do utilizador, o histórico de eventos, as intenções de inferência e os jobs só crescem. A RC60 admite a expiração de [sondas automáticas](warm.md#limites) substituídas por uma observação posterior ou de uma geração já retirada. A época e a revisão da réplica nunca diminuem. Um estado mais antigo ou de outra linhagem devolve `request_conflict` e o ficheiro fica intacto. Trata este conflito como sinal de dois escritores ou de um restauro anterior.
- O Fleet nunca substitui um ficheiro que não consiga verificar por completo, incluindo uma base ativa copiada para o mesmo caminho.

Agenda `save` depois das alterações relevantes. Tudo o que acontecer depois da última cópia é desconhecido no restauro.

## Verificar

`verify` lê a cópia sem a alterar. Recalcula o selo do cabeçalho e o SHA-256 do documento, confirma a codificação canónica e o esquema e compara o cabeçalho com o conteúdo. Uma falha devolve `store: corrupt state` ou `invalid_state`. A resposta indica a sequência, a data, o gestor, o par, a revisão, a época, as contagens, a validade máxima das concessões em `grantsUntil` e os itens que exigem atenção. Mostra também o estado da base local (`absent`, `active`, `quarantine` ou `unreadable`), se a cópia já foi reivindicada por um restauro e o que ainda impede a libertação.

Verifica as duas cópias regularmente. Uma cópia corrompida não é reparada. Guarda uma nova a partir da autoridade.

## Restaurar após a perda dos dois nós

Usa este procedimento só quando a origem e a reserva estiverem perdidas.

1. **Confirma a perda.** Garante que nenhum dos dois nós pode voltar. Apaga ou isola as VMs no fornecedor e retira-lhes o transporte da réplica, as chaves SSH e as credenciais dos adaptadores. Uma máquina que regresse continua a ser um segundo escritor, porque a cópia não a consegue travar.
2. **Escolhe a cópia.** Corre `verify` nas duas cópias e escolhe a de maior sequência da mesma linhagem. Regista o resumo e a data.
3. **Prepara o anfitrião.** Usa um HOME com `~/.local/state/fleet` vazio, a mesma versão da CLI e uma política privada com o mesmo `manager.id` e o mesmo modo, real ou simulado. Não declares o par perdido. Uma `replica` só é aceite como `source` de um par novo e sem `replaces`. `protection` não é aceite.
4. **Restaura.** Corre `restore` com a cópia escolhida. O Fleet exige uma base ausente, escreve uma quarentena e reivindica a cópia. A quarentena é recusada pelos comandos normais, pelo daemon e pelas importações de réplica. A cópia reivindicada deixa de aceitar novas gravações e outro restauro. A repetição do mesmo comando é segura. Se ambos os passos ficarem incertos, repete `restore` com a mesma cópia.
5. **Se aparecer uma cópia mais recente da mesma linhagem**, corre `restore` com ela. Substitui a quarentena mantendo o seu ID. Uma cópia mais antiga é recusada.

O Fleet recusa o restauro sobre uma base existente, ativa ou ilegível. Não apagues uma base para forçar o restauro. Se a base existir, o nó não está perdido.

## Reconciliar antes da libertação

Revê `attention` na resposta do `restore` ou do `verify`.

| Item | Significado | Ação |
|---|---|---|
| `effect_unknown:ID` | Havia uma chamada registada sem resultado conhecido. | Consulta o fornecedor pelo ID da etapa. Não repitas a criação. |
| `receipt:ID` | Um executor depositou o resultado da chamada. | O Fleet aplica-o na libertação, como faria um novo gestor. |
| `queued:ID`, `running:ID`, `blocked:ID` | Trabalho por concluir. | Decide caso a caso depois da libertação. |
| `job_active:ID` | Um job podia estar em execução. | Confirma no executor. O mesmo ID nunca volta a submeter. |
| `grant:CHAVE` | Concessão registada na cópia. | Revoga-a no T3 ou espera pela validade. |
| `machine:NOME.GERAÇÃO:FASE` | Máquina conhecida na cópia. | Confirma identidade, arranque e custo no fornecedor. |

Depois procura no fornecedor e no T3 recursos e concessões criados **após** a data da cópia. A cópia não os conhece. Revoga as concessões e retira os recursos órfãos pelo fornecedor. Não os adotes automaticamente.

## Libertar

Corre `release` com a mesma cópia reivindicada. O Fleet recusa com `operation_in_progress` e lista os bloqueios enquanto houver concessões ou prazos de execução ainda válidos, ou se o relógio estiver antes da data da cópia. Repete depois de `grantsUntil`.

A libertação converte a quarentena numa base normal, numa só transação:

- remove o titular e o par perdido e volta ao documento sem réplica;
- consome os recibos depositados e aplica a regra habitual às chamadas sem recibo;
- passa as operações em fila para `blocked` e as chamadas desconhecidas para `uncertain`, com `checkpoint_restored`;
- coloca as máquinas em `quarantined`, exceto as que aguardam confirmação de libertação;
- esquece as concessões expiradas e não cria nenhuma nova;
- preserva operações, histórico, intenções de inferência, jobs e gerações.

Nada corre sozinho. O daemon não sonda máquinas em quarentena nem refaz a malha. Os jobs ativos continuam a admitir apenas consultas de estado.

## Depois da libertação

1. Para cada operação, usa `fleet operation get`. Numa chamada pendente, `operation resume` só faz a consulta que o adaptador suporte. Sem consulta segura, fica em `uncertain`. Numa operação `blocked` sem chamada pendente, `resume` executa os passos seguintes. Usa-o só depois de confirmares o estado no fornecedor. Cancela o que não deve continuar.
2. Para cada máquina confirmada no fornecedor, volta a aplicar o perfil aprovado com `apply`. A malha regressa com concessões novas, sujeitas às verificações habituais. Para uma máquina inexistente, usa `remove` ou `destroy`. Para uma remoção em `cleanup_pending`, confirma a libertação como habitualmente.
3. Prefere nomes novos para máquinas novas. Gerações criadas depois da cópia são desconhecidas.
4. Guarda imediatamente uma cópia num **ficheiro novo**. A cópia reivindicada fica fechada.
5. Para voltar a ter reserva, configura um par novo e corre `fleet replica seed`, como descrito na [preparação da réplica](operations.md#preparação).

## Limites

- O selo deteta corrupção e alterações acidentais, mas não é uma assinatura. Quem escreve no diretório privado pode forjar uma cópia.
- Perdem-se as alterações posteriores à última cópia. A cópia não prova que é a mais recente.
- A reivindicação só protege o próprio ficheiro. Duas cópias diferentes restauradas em dois anfitriões criam dois escritores. Restaura num único anfitrião.
- A espera pelas concessões cobre apenas as que a cópia conhece. Renovações e concessões posteriores exigem a verificação manual.
- O documento selado tem de caber no limite de 16 MiB do SQLite privado, incluindo o cabeçalho.
- Só o estado de gestão é copiado. A política, os executáveis, as credenciais, os diários dos adaptadores e da inferência, as conversas T3 e os ficheiros das máquinas exigem cópias próprias.
