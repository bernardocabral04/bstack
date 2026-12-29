# Disco de trabalho na troca de VM

[Início](../README.md) · [Conversas](thread.md) · [Cópias da gestão](checkpoint.md)

[`scripts/continuity/workspace.py`](../scripts/continuity/workspace.py) leva um checkout Git dedicado a uma tarefa de uma VM para outra. Precisa de Python 3.11 ou posterior e do Git. A publicação no armazenamento externo, a conversa e a CLI ficam a cargo de quem o chama.

```python
capture(root: Path, dest: Path) -> dict
restore(src: Path, root: Path) -> dict
```

As duas funções devolvem o mesmo resumo, sem caminhos nem conteúdo:

| Campo | Significado |
|---|---|
| `head` | Commit de partida |
| `files` | Caminhos com alterações locais, incluindo apagados. Não conta o total do checkout |
| `dirty` | `files` é maior do que zero |
| `requiresBase` | O histórico não foi copiado. O destino tem de começar num clone limpo em `head` |

## Procedimento

1. **Para o agente e os processos que escrevem no checkout.** Uma alteração durante a captura dá `changed`.
2. **Cria `dest`** vazia, com permissões 0700, fora do checkout, e chama `capture`. Em caso de erro, `dest` volta a ficar vazia.
3. **Publica os dois ficheiros em conjunto**, `manifest.json` e `objects.pack`. Guarda o SHA-256 de ambos num registo de confiança fora do pacote. O selo interno deteta corrupção, mas não é uma assinatura.
4. **No destino, repõe os dois ficheiros** numa pasta 0700, sem mais nada, e confirma os SHA-256.
5. **Prepara `root`.** Com `requiresBase: false`, cria uma pasta vazia. Com `requiresBase: true`, instala um clone limpo com HEAD exatamente em `head`.
6. **Chama `restore`** e compara o resumo com o da captura.
7. **Só depois retira a VM de origem.** Com `requiresBase: true`, `head` pode ser um commit que só existe na origem. Enquanto a base não estiver confirmada no destino, a origem é a única cópia desse histórico.

O utilizador que chama as funções tem de ser o dono das pastas.

## O que é preservado

- O commit, a branch ou o HEAD destacado, e o histórico alcançável a partir de HEAD. Um clone superficial continua superficial.
- O índice e o disco em separado, incluindo um ficheiro com uma versão staged e outra por cima.
- Ficheiros novos não ignorados, apagados, `git add -N`, bit de execução e ligações simbólicas relativas para dentro da raiz.
- Os bytes exatos do disco. Filtros, hooks e conversões de fim de linha não correm.

Ficam de fora os ficheiros ignorados, a configuração e os hooks do Git, os remotes, o reflog, as tags, as outras branches e as pastas vazias. Os ficheiros restaurados ficam com permissões 0600 ou 0700. Depois do restauro, configura de novo a identidade, o remote e filtros como o LFS. Um ficheiro LFS vem com o conteúdo do disco e aparece como modificado até o filtro estar configurado.

## Segredos

A captura procura formatos conhecidos de credenciais nos conteúdos, nas mensagens de commit e nos nomes de ficheiros.

- **Nas alterações locais**, falha com `secret` e indica o caminho. Não omite o ficheiro, porque isso perderia trabalho em silêncio. Retira o segredo ou ignora o ficheiro no Git.
- **No histórico**, não copia nenhum commit e devolve `requiresBase: true`. Um `.env` confirmado no histórico tem o mesmo efeito.

A pesquisa não prova a ausência de segredos. Não reconhece palavras-passe sem formato próprio nem conteúdo comprimido. Trata a cópia como privada.

O motivo de `requiresBase` está em `baseReason` no manifesto: `history_secret`, `history_size` (mais de 4 GiB sem compressão ou um objeto acima de 256 MiB) ou `partial_clone`.

## Erros

Todas as falhas previstas são `WorkspaceError`, com um `code` estável. A mensagem pode indicar caminhos, nunca conteúdo.

| Código | Ação |
|---|---|
| `changed` | Para o agente e repete a captura |
| `secret` | Retira ou ignora o ficheiro indicado |
| `operation_in_progress`, `conflict` | Conclui ou aborta o merge, o rebase ou a operação Git |
| `unsaved_refs` | Trata do stash ou da branch local com commits fora de HEAD e dos remotes |
| `hidden_entry` | Retira `skip-worktree` ou `assume-unchanged`. Um checkout parcial não é suportado |
| `special_file`, `unsafe_link`, `unsafe_path` | Retira o ficheiro indicado ou ignora-o no Git |
| `nested_repository`, `submodule`, `not_a_checkout`, `no_commit` | Usa um clone próprio, com commits e sem repositórios dentro |
| `too_large` | O limite é 256 MiB por ficheiro e 2 GiB de alterações |
| `unsafe_folder` | Corrige o dono, as permissões ou a localização da pasta |
| `occupied` | O destino tem conteúdo ou a base tem alterações. Usa outra pasta |
| `base_required`, `base_mismatch` | Instala um clone limpo em `head` |
| `base_spoiled` | A base ficou a meio. Descarta-a e repete com outra |
| `invalid_copy`, `invalid_data`, `missing_object` | Volta a obter a cópia ou a base |
| `verify_failed`, `git_failed`, `io_error` | Mantém a origem e investiga |

Um restauro falhado numa pasta vazia retira tudo o que criou. Se o processo morrer a meio, fica `.fleet-restore` em vez de `.git`. Descarta essa pasta e usa outra.

## Limites

- Duas capturas do mesmo estado, na mesma máquina, dão os mesmos bytes. Entre máquinas ou depois de um `git gc`, o pacote pode mudar sem o conteúdo mudar.
- A captura lê o checkout duas vezes e compara conteúdo, índice, HEAD e datas de alteração. Não bloqueia escritores. O que mudar depois de `capture` devolver não está na cópia.
- No macOS, um nome com acentos decompostos pode ser recusado. A cópia falha, não perde o ficheiro.
- Num destino que não distinga maiúsculas, dois nomes que só difiram nisso fazem falhar o restauro.
- Numa base com conversão de fins de linha, uma alteração local a um ficheiro convertido é recusada com `occupied`.

## Testes

```sh
unset CPA_POOL_KEY; umask 077
python3 -B -m unittest discover -s tests/cloud/rc55/workspace -v
```

Usam o Git real em repositórios temporários, sem rede.
