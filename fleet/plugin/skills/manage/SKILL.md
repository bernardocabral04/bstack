---
name: manage
description: Usa a CLI Fleet para consultar capacidade, escolher uma máquina própria e executar trabalho nela, pedir trabalho cloud autorizado, recuperar uma conversa ou diagnosticar falta de capacidade.
---

Confirma que `fleet` é o executável da instalação aprovada no PATH. Compara o caminho devolvido por `readlink -f "$(command -v fleet)"` com a instalação indicada pela política local. Resolve qualquer divergência antes de consultar o gestor.

```sh
fleet status --json
```

Exige `version: 1`. Usa `fleet monitor --json` para acompanhar alertas. Trata os que têm `notify: true`. Código 5 significa leitura incompleta. Quota e custo desconhecidos não autorizam despesa.

Se um comando desta skill devolver `invalid_arguments` ou «Argumentos inválidos», a instalação é anterior à skill. Indica a versão e o comando em falta. Continua só com os comandos que ela reconhece.

## Trabalhar numa máquina própria

Segue a política local de admissão e encaminhamento. Respeita o destino indicado pelo utilizador e os requisitos do trabalho. Se faltar capacidade, verifica a fila e as alternativas permitidas antes de pedir cloud. Um lugar ocupado ou um erro de ligação não autorizam uma criação.

1. Para uma máquina obrigatória usa `fleet run --machine NOME --home --dry-run -- COMANDO`. Se estiver indisponível, espera por ela. Para escolha automática, consulta `fleet pool list --json` e `fleet pool status NOME --json` e planeia com `fleet run --pool NOME --home --dry-run -- COMANDO`.
2. Confirma no plano que `target` corresponde ao destino autorizado, com `canRun: true` e sem bloqueios. Sem destino, segue [Falta de capacidade](#falta-de-capacidade). A resposta já vem em JSON e este percurso recusa `--json`. Um comando de projeto dispensa `--home` e, num destino remoto, exige um checkout limpo, na mesma pasta e revisão das duas máquinas.
3. Retira `--dry-run` para executar. O cliente espera pelo fim e não há ID para retomar. Guarda o stdout, o stderr e o código de saída. A linha `Fleet · NOME → DESTINO` no stderr assinala um envio remoto. O código devolvido é o do comando, exceto quando o stderr traz uma recusa do Fleet.
4. Confirma o resultado por uma prova do próprio trabalho, como um resumo recalculado. Termina quando `fleet inspect DESTINO --json` mostrar a vaga livre em `data.heavy_jobs` e os temporários do comando tiverem desaparecido.

Com o código 255 o resultado é incerto. Procura no destino o processo, a vaga e o efeito esperado. Repete apenas com prova de que o comando não correu.

## Pedir capacidade cloud

Na Anthropic, usa apenas vagas com prova válida dentro dos limites da política. No Codex, trata cada pedido como uma tarefa individual. Se perderes o cliente, confirma o resultado e o fim do turno em separado. Um recibo Git prova o trabalho, mas pode faltar a confirmação de que o turno terminou.

1. Quando a política permitir cloud, confirma o perfil e as capacidades com `fleet doctor cloud --json` e `fleet warm status --json`. Uma máquina com prova expirada exige nova verificação. Um gestor ativo trata da reposição. Não envies mensagens para manter sessões vivas.
2. Planeia `fleet run --pool cloud --request-id ID --dry-run --json -- COMANDO`. Usa um ID estável sem dados pessoais. Um plano bloqueado também devolve `planned` e código 0. Avança só com `data.obstacles` vazio e depois de confirmares o destino, os limites e a revisão.
3. Retira apenas `--dry-run` para executar o pedido autorizado. O gestor reutiliza uma máquina ou cria uma geração dedicada conforme a política. A tarefa Git de diagnóstico não substitui o trabalho de projeto.
4. Consulta `fleet job status ID --json` ou `fleet operation get ID_DA_OPERAÇÃO --json`. O gestor pode iniciar o trabalho depois da saída do cliente. Decide pelo resultado em `data.job.status` e `data.job.exitCode`. O código 3 com `cleanup_pending` só indica que falta fechar a máquina e pode acompanhar um trabalho falhado.

### Retomar sem duplicar

Conserva o ID e os argumentos. Nunca reenvies um efeito só porque demorou.

- `uncertain` na criação: corre o comando de `nextAction`, normalmente `fleet operation resume ID_DA_OPERAÇÃO --json`. A retoma consulta o fornecedor. Quando ficar `completed`, repete o pedido original com o mesmo ID.
- `uncertain` no trabalho: consulta `fleet job status ID --json` até haver recibo.
- `running` depois da morte do cliente: o pedido fica reservado até oito minutos. Espera e retoma então a operação.

## Falta de capacidade

Identifica o motivo, indica o que falta para retomar e mantém a política como está.

| Sinal | Ação |
| --- | --- |
| `wait` com `slots`, `carga`, `RAM` ou `disco` | Espera pela vaga ou usa outro pool que a política admita |
| `unconfirmed` | A leitura falhou. Repete-a uma vez. Se persistir, trata o destino como indisponível |
| `busy` na cloud | O limite do fornecedor está ocupado, incluindo por gerações em `cleanup_pending` |
| `cost_unknown`, `budget_exceeded`, `profile_not_approved`, `adapter_not_approved` | Falta uma decisão do operador |
| `invalid_policy` no pedido cloud ou em `fleet warm status` | A política desta máquina não autoriza esse comando ou não tem reserva |

## Executar uma revisão aprovada

Em máquinas com `fleet-compute`, confirma as capacidades `project-v1` e `receipt-v1`, a autorização do destino e o comando exato. Usa `fleet run --on PERFIL --request-id ID --json -- project-v1 NOME sha256:RESUMO COMANDO`. Para um segundo trabalho simultâneo, usa outra máquina. Depois do fim, pede `fleet job collect ID --json`. Confirma a revisão, o resumo e os artefactos em `data.result` antes de pedir `fleet job discard ID --json`. Com resultado incerto, preserva o destino e o ID.

## Recuperar ou fechar

- Para uma migração autorizada com políticas e canais preparados, usa `fleet continuity migrate --policy CAMINHO`. Se perderes a resposta, retoma com o mesmo ficheiro. Confirma a identidade da máquina, da thread e o resultado. Perante `source_not_fenced`, `turn_interrupted` ou `reconciliation_required`, verifica a origem e os recibos antes de continuar. Nunca libertes um destino que ainda possa executar a thread.
- Na OpenAI, `task_verified` só abrange o turno. Para o interromper a pedido, usa `fleet job cancel-turn ID --json`. Confirma a paragem na operação original. Se o cliente desapareceu, o turno pode continuar. Para acompanhar a criação repete o pedido original com os mesmos argumentos e ID. Um novo ID pode gastar outro turno.
- Perante `dispatch_withdrawn` ou `observation_expired`, inspeciona a geração original e confirma a política ou a observação antes de retomar.
- Deixa os destinos partilhados ao gestor. Para retirar uma geração dedicada, confirma primeiro a propriedade e a ausência de trabalho com `fleet inspect NOME --managed --json`. Planeia `fleet destroy NOME --generation N --dry-run --json`. Para um efeito autorizado, substitui `--dry-run` por `--request-id ID`. Confirma a revogação.
- `cleanup_pending` com `archived` prova o arquivo, não a libertação. Mantém a reserva de orçamento. Quando o fornecedor provar a libertação, regista-a com `fleet operation confirm-release ID_DA_OPERAÇÃO --generation N --external-id ID_EXTERNO --json`.
