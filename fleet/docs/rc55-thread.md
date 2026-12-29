# RC55 · Copiar uma conversa T3 para outra VM

[Workspace](rc55-workspace.md) · [Módulo](../scripts/continuity/thread_state.py) · Testes · Ensaio com T3 real

**Uma conversa parada muda de máquina com o mesmo ID e o mesmo histórico e aceita a mensagem seguinte.** Uma conversa interrompida leva o histórico e o que ficou por confirmar como contexto para uma conversa nova. Provado no Mac e na Linux Box 2 com T3 0.1.17 real e um agente local, sem contas nem modelo. Falta o ensaio numa VM com um fornecedor real.

## Porque não se importa uma execução a meio

O T3 trata as execuções abertas quando arranca. No ensaio de controlo copiámos a base inteira de um servidor morto a meio de um turno. O T3 de destino cancelou essa execução, criou outra e enviou um pedido ao agente sem ninguém o pedir. Isto acontece com a configuração por omissão (`continueThreadsAfterServerUpdate`). Como a origem pode já ter produzido efeitos, repetir seria inseguro.

## Interface

```python
capture(root, thread_id, dest) -> dict
restore(src, root, thread_id, *, workspace=None) -> dict
```

`root` é a pasta que se passa a `--base-dir`. `dest` tem de existir, vazia e com permissões 0700. Em `restore`, `root` pode ainda não existir. `workspace` é o caminho final do projeto quando difere do da origem, e pode ser criado depois.

| Campo | Significado |
| --- | --- |
| `state` | `idle`: nada em aberto. `running`: há trabalho aberto e o servidor está vivo, ou não há prova de que parou. `interrupted`: há trabalho aberto e o servidor parou, ou a última execução foi cancelada. `unknown`: estado que não conhecemos |
| `messages` | Mensagens gravadas na conversa |
| `restored` | `native` só depois de importar e verificar a mesma conversa. Em `capture` é sempre `handoff` |
| `canResume` | A mesma conversa pode receber a mensagem seguinte. Em `capture` é sempre `false` |
| `requiresReconciliation` | O trabalho não terminou com prova. Inclui uma última execução falhada |
| `nativeCandidate`, `blockers` | Se a cópia permite a importação e os códigos que a impedem |
| `missing` | O que falta no destino depois de importar: `workspace` ou `provider` |
| `handoff` | Pasta do contexto, relativa a `root` |
| `sourceLive`, `masked`, `digest` | Servidor de origem ativo, credenciais mascaradas e resumo da cópia |

`state`, `messages` e `requiresReconciliation` são iguais nas duas chamadas. A mesma origem produz sempre os mesmos ficheiros. Um erro lança `ThreadStateError` com um código curto, sem texto da conversa.

## Quando a importação é nativa

A última execução tem de estar `completed`, sem nada em aberto, e o destino não pode ter outros projetos ou conversas. Se `root` não tiver base de dados, é criada com o esquema da origem e só aparece depois de verificada. Se já existir, o esquema tem de ser igual e o servidor tem de estar parado.

Nos outros casos sai um handoff com a razão em `blockers`.

| Código | O que fazer |
| --- | --- |
| `destination_running` | Parar o T3 de destino e repetir `restore` |
| `destination_not_empty`, `schema_mismatch` | Usar uma base nova. Em `schema_mismatch`, a mesma versão do T3 |
| `state_*`, `active_run`, `open_*`, `pending_*`, `streaming_message`, `background_work`, `last_run_failed` | Reconciliar a partir do handoff |
| `linked_threads` | A conversa nasceu de outra ou delegou trabalho. A outra não é copiada |
| `automation`, `guest_share`, `attachments`, `unsupported_rows:*` | Tratar à mão. O T3 agiria sozinho ou faltariam dados |
| `credential_suspected` | Rever o texto mascarado no handoff |

Repetir `restore` é seguro. Se a conversa já lá estiver, nada é escrito, mesmo que tenha avançado. Outra conversa com o mesmo ID devolve `destination_conflict`.

## O que segue e o que fica

- **Segue:** o projeto, os eventos, as mensagens, as execuções e a referência da sessão do agente, só da conversa pedida.
- **Fica:** a fila de efeitos, `auth_*`, emparelhamentos, segredos, `environment-id`, `settings.json`, outras conversas e a sessão do próprio fornecedor. O T3 de destino cria uma identidade nova.
- **Contexto do modelo:** a sessão do fornecedor não existe na VM nova. O ensaio confirmou que o T3 abre outra e lhe entrega o histórico copiado com a mensagem seguinte.
- **Credenciais no texto:** um padrão suspeito impede a importação e é mascarado no handoff. A deteção cobre formatos comuns, não todos. O próprio pacote contém a conversa e tem de ser tratado como privado.

## Handoff

Fica em `root/continuity/<id>/`. O `handoff.json` tem todas as mensagens, o estado de cada execução e as ações sem conclusão confirmada. O `prompt.md` tem as mensagens mais recentes, até 100 000 unidades, porque o T3 recusa mais de 120 000. Avisa que os pedidos antigos já foram enviados. O módulo não o envia. Essa decisão é do operador, depois de reconciliar.

## Critérios verificados

Em 24 de dezembro de 2026, no Mac:

- **T3 real, 3 ensaios em 35,3 s.** A conversa importada não enviou nada nos 4 s após o arranque. Depois completou um turno novo com o mesmo ID, no novo caminho do projeto, a partir de cópias feitas com o servidor ativo e parado, em base nova e em base criada pelo T3. A conversa interrompida deu um handoff com o pedido por concluir e zero turnos no destino.
- **SQLite sintético, 30 testes em Python 3.12 e 3.15.** Origem inalterada, isolamento de outras conversas e sessões, estados abertos, credenciais, destinos ocupados, pacotes alterados, repetição e permissões.

```sh
unset CPA_POOL_KEY; umask 077
cd tests/cloud/rc55/thread
python3 -B -m unittest test_thread_state
FLEET_RC55_T3="$HOME/.t3/runtime/versions/0.1.17/t3" \
  ~/.agents/bin/agent-home fleet run --suite -- python3 -B -m unittest test_real_t3
```

O fixture tem o esquema do T3 0.1.17 e uma conversa sintética.

## Limites

- **Interface interna do T3.** Lemos e escrevemos SQLite sem contrato público. Só a versão 0.1.17 foi testada. Com base nova, não verificamos que o T3 de destino é da mesma versão: uma versão anterior pode não abrir o esquema.
- **Cópia com o servidor ativo.** É coerente, mas pode ficar atrasada logo a seguir. Para a troca final, para o T3 da origem e volta a copiar. O módulo não impede que as duas máquinas continuem a mesma conversa. Isso cabe ao controlador.
- **`canResume` não prova o acesso ao fornecedor.** Confirma a conversa, o projeto e que o fornecedor não está desativado. A autenticação não é testada.
- **Conversas em worktree** mantêm o caminho do worktree. `workspace` só altera a raiz do projeto.
- **Pontos de restauro.** Os registos seguem, mas as referências Git dependem da cópia do workspace.
- **Tamanho.** A importação aceita até 12 MiB comprimidos. Acima disso sai um handoff.
- Faltam anexos, conversas ligadas, importação de conversas interrompidas depois de reconciliadas, VM e fornecedor real.
