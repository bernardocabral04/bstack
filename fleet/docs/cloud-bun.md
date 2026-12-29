# Testes Bun numa VM nova

[Pools de máquinas](machine-pools.md#pool-cloud) · [Adaptador Anthropic](../adapters/anthropic/README.md#primeira-tarefa-de-computação) · Provas

`fleet run --pool cloud -- bun test` pode criar uma VM na Anthropic, enviar um projeto Bun pequeno e correr os seus testes. O operador aprova antes a pasta e o SHA-256 do conteúdo. Qualquer alteração na pasta retira a aprovação para novos envios.

## Preparar

1. Escolhe uma pasta que cumpra as [regras do projeto](#regras-do-projeto) e revê todos os ficheiros. O conteúdo passa pela conta Claude do operador e fica na conversa.
2. Obtém o resumo. O comando só lê ficheiros. Se recusar o projeto, escreve o motivo no stderr e termina com 3.

   ```sh
   python3 -B scripts/rc34_bun.py /caminho/absoluto/do/projeto
   ```

3. Põe o caminho e o resumo no destino, em `~/.config/fleet/anthropic.json`. `image` continua obrigatório.

   ```json
   {"firstTask": "bun-test-v1", "bunProject": {"path": "/caminho/absoluto/do/projeto", "sha256": "<64 hex>"}}
   ```

4. Põe o mesmo resumo em `cloudPool.bunProjectSha256` na [política do coordenador](machine-pools.md#executar-um-projeto-bun-aprovado). No pacote RC34, o utilitário de cálculo do resumo fica em `libexec/fleet_bun.py`.

Um destino aceita uma única tarefa. Com `bun-test-v1` recusa `git-roundtrip-v1` e vice-versa. O caminho tem de ser o real, sem ligações simbólicas. No macOS, `/tmp` é uma ligação para `/private/tmp`.

## Regras do projeto

| Regra | Limite |
| --- | --- |
| Ficheiros | 24, até cinco níveis, 24 KiB no total e 6000 caracteres depois de comprimir e codificar em base64 |
| Extensões | `.ts`, `.tsx`, `.js`, `.jsx`, `.mts`, `.cts`, `.mjs`, `.cjs`, `.json`, `.md`, `.txt` e `.snap`, em UTF-8 |
| Nomes | Letras, algarismos, `_`, `.` e `-`, sem ponto inicial |
| Obrigatório | `package.json` na raiz e um ficheiro de teste reconhecido pelo Bun |
| `package.json` | Campos conhecidos, sem dependências, `workspaces` ou scripts de instalação |

Só `.git`, `.gitignore` e `.DS_Store` ficam de fora sem recusa. Qualquer outro ficheiro fora das regras recusa o projeto inteiro, incluindo `node_modules`, `bunfig.toml`, `bun.lock` e ligações simbólicas ou físicas. O adaptador recusa `.env`, nomes habituais de credenciais e formatos conhecidos de chaves. Esta pesquisa não garante a ausência de segredos.

| Motivo | Significado |
| --- | --- |
| `project_changed` | O conteúdo já não corresponde ao resumo aprovado |
| `project_missing`, `project_unreadable` | Pasta inexistente, caminho relativo ou leitura recusada |
| `project_symlink`, `project_file`, `project_text` | Ligação simbólica, ficheiro não permitido ou conteúdo que não é texto |
| `project_secret` | Nome ou conteúdo com aspeto de credencial |
| `project_package`, `project_dependencies`, `project_scripts` | `package.json` fora das regras |
| `project_tests`, `project_too_large` | Sem testes ou acima dos limites |

## Execução

`preflight`, `create` e o envio do trabalho releem a pasta. Uma recusa em `preflight` ou `create` acontece antes de abrir o browser. No envio, o adaptador compara três valores: o resumo do pedido, o da configuração e o do conteúdo lido. Envia exatamente os bytes que conferiu.

O projeto segue comprimido em base64 dentro de um argumento JSON entre plicas. O texto dos ficheiros nunca aparece na shell nem nas instruções ao modelo. A VM confere a sessão, o arranque, o ambiente T3, o selo e a imagem, reserva o recibo e só depois confere o conteúdo. Uma entrega duplicada nunca volta a correr os testes.

Os testes usam o Bun que já existe na VM, numa pasta temporária da geração, com `HOME` vazio, sem variáveis da sessão e com a instalação automática desligada. A execução tem 30 segundos. No fim, o script termina o grupo de processos e apaga a pasta.

## Resultado

| Estado | Motivo | `exitCode` | Significado |
| --- | --- | --- | --- |
| `succeeded` | `verified` | 0 | Testes concluídos com relatório |
| `failed` | `exit_nonzero` | O do Bun, ou 128 mais o sinal | Testes falhados ou erro ao carregar |
| `failed` | `time_limit` | 124 | Passou os 30 segundos |
| `failed` | `report_missing` | 0 | Um teste terminou o processo antes do fim |
| `failed` | `launch_failed` | Ausente | Bun ausente ou conteúdo alterado no transporte. Os testes não arrancaram |
| `running` | `turn_running` | Ausente | A página ainda mostra o turno em curso |
| `uncertain` | Vários | Ausente | Sem prova do desfecho. Consulta com o mesmo ID |

O recibo liga o resumo do projeto, o recibo do trabalho, o ambiente, o arranque, a versão do Bun, o código de saída e as contagens. O adaptador recalcula-o antes de aceitar o resultado. Após o arquivo, o adaptador só devolve recibos concluídos no diário local. Consultar `status` ou `logs` não reabre a sessão. A pasta do projeto pode ser removida depois do envio. A CLI continua a exigir a política aplicável para consultar o adaptador.

`fleet job logs ID` mostra a versão do Bun, as contagens e o ficheiro e a linha de até oito testes falhados. A saída dos testes fica na VM e é descartada. Corre `bun test` localmente para ver o detalhe.

## Limites

- O código aprovado corre com o utilizador da sessão. O ambiente está limpo, mas o processo pode ler ficheiros e processos desse utilizador e usar a rede que a VM permitir. Aprova apenas código em que confias.
- Um processo que os testes separem do grupo pode continuar até à destruição da máquina.
- O recibo vem pela página do Claude. Deteta erros de cópia e respostas de outro trabalho. Não é uma atestação independente da VM.
- O modelo copia o comando codificado. Um erro de cópia dá `launch_failed` sem correr testes. Um pedido novo exige outro ID.
