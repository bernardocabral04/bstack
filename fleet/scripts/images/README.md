# Imagens privadas do Fleet

O [gerador](build.py) produz dois scripts Bash para Linux x86-64 com o mesmo código da CLI. Os scripts e os blocos privados de `sources.env` transportam um arquivo XZ com os ficheiros Go compilados em `cmd/fleet` para linux/amd64, os dados embutidos, o auxiliar SQLite e os ficheiros de módulos. Qualquer pessoa com acesso ao script pode ler o código. Usar apenas em ambientes privados.

## Preparação offline

A preparação corre no computador do operador, sem rede. O conjunto de fontes vem de `go list -deps` com `GOPROXY=off`, para linux/amd64, e inclui o `executor`. Os comentários e a indentação fora de literais são retirados, mas as diretivas `//go:` e todas as linhas ficam. Com `-buildid=`, o executável compilado a partir do script é idêntico byte a byte ao compilado no checkout com o mesmo Go. Os pins já não estão no código e são passados como argumentos.

O [construtor da versão](../../docs/install.md#criar-o-pacote) corre todos os passos a partir de uma cópia congelada e deixa o resultado em `images/`. Para repetir só as imagens, com `$out` já criado por ele:

```sh
umask 077
unset CPA_POOL_KEY
img=$(mktemp -d "$HOME/.fleet-image.XXXXXXXX")
python3 -IB "$out/src/scripts/images/build.py" --sources
GOTOOLCHAIN=go1.26.6 python3 -IB "$out/src/scripts/images/build.py" "$img" --version "$v" \
  --fleet "$out/fleet-linux-amd64" --profile sha256:PERFIL --source-sha RESUMO_FONTES --check-build --split
python3 -IB "$out/src/scripts/images/first_use.py" "$img"
```

`PERFIL` é o campo `data.digest` de `fleet profile show default --json`, também registado no manifesto da versão. `RESUMO_FONTES` é o `sourceSha256` do primeiro comando, depois de rever as fontes.

O gerador recusa:

- fontes diferentes do resumo revisto;
- um `--fleet` que não seja ELF x86-64, ou versão e perfil inválidos;
- scripts acima de `--max-size`, por omissão 64 000 bytes, com erros de sintaxe Bash ou ficheiros de saída já existentes.

`--check-build` extrai o arquivo como a imagem faz e compila-o com Go 1.26.6 sem proxy. Exige que o resultado coincida com `--fleet`. Não descarrega a toolchain. Se ela não estiver em cache, recusa.

O gerador escreve `anthropic.sh`, `openai.sh` e `images.json`, com a versão, o Go, os resumos das fontes, do executável e de cada script, o perfil e se a compilação foi verificada. O passo `first_use.py` verifica os dois scripts e os blocos, cria `first-use.sh` e escreve `deployed.json` com os ficheiros preparados para carregar. O manifesto local não atesta a instalação na cloud. Passar `deployed.json` a `fleet_install.py release` para o juntar à [versão comum](../../docs/install.md#versão-comum). Cada script mostra `FLEET_INSTALLED VERSÃO DIGEST DESTINO` no fim.

## Instalação

O limite da Anthropic é 64 KB. Com `--split`, os dois instaladores usam a mesma cauda do arquivo, em variáveis `FLEET_SRC_00`, `FLEET_SRC_01` e seguintes. O número e o tamanho total constam de `envParts` e `envBytes` no manifesto. Colar o conteúdo integral de `sources.env` no campo de variáveis do novo ambiente privado. Não há segredos nos blocos, mas contêm código do projeto. Conferir o resumo do ficheiro com `envSha256`. Uma parte em falta ou adulterada impede a extração das fontes. Manter as variáveis enquanto a imagem estiver em uso.

**Confirmar primeiro o limite de variáveis de cada fornecedor.** O RC27 usou 9 variáveis e 28 942 bytes, comprovados nos dois. O RC33 confirmou 17 variáveis e 59 417 bytes em sessões novas da Anthropic e do Codex. Uma parte cortada faz a instalação falhar sem extrair ficheiros.

- Na Anthropic, usar o ficheiro **`first-use.sh`** gerado por [first_use.py](first_use.py). O ambiente é pessoal, sem repositório, com rede limitada a `proxy.golang.org`, `sum.golang.org` e `storage.googleapis.com`. A fase de preparação descarrega o compilador e os módulos. As variáveis só chegam à sessão. O primeiro `fleet profile show default --json` compila então com `GOPROXY=off`, compara o binário e o perfil com as referências, e substitui o lançador pelo executável. Esta variante requer escrita em `/usr/local/bin` e usa `/opt/fleet-VERSÃO`, que tem de ser novo. O resumo de `anthropic.sh` no manifesto identifica a base usada pelo gerador. O resumo do script realmente carregado consta da prova RC27.
- No Codex Cloud, usar **Only me** e um repositório privado de laboratório. Aguardar o fim da preparação automática do repositório antes de editar. Uma atualização automática pode criar um conflito com as edições locais. Confirmar novamente as variáveis e o script depois de o resolver. Confirmar que a instrução de arranque descreve apenas o Fleet. Para a compilação RC33 bastam `dl.google.com`, `proxy.golang.org`, `sum.golang.org` e `storage.googleapis.com`. Limitar o Git ao laboratório e desligar o SSH da imagem. Em **Install script**, apagar todo o texto anterior e verificar o campo vazio antes de colar `openai.sh`. O editor pode manter comandos antigos no fim. Guardar e usar **Apply to this chat**.
- Na conversa de preparação do Codex, pedir a verificação do SHA-256 do script completo com uma quebra de linha final e a execução única se coincidir. Confirmar o código de saída, o executável em `/workspace/.lab-tools/bin/fleet` e o perfil. Só então confirmar **Only me** e usar **Save for future chats**. Aguardar a confirmação da nova versão privada. A gravação do texto no painel, por si só, não comprovou que o executável ficou disponível.
- O [instalador comum](install.sh.in) requer Bash, Python 3 com SQLite e LZMA e utilitários GNU. A Anthropic usa o Go disponível com seleção de versão. No Codex, o [passo de compilação](openai-go.sh) descarrega o Go 1.26.6 de `dl.google.com` e verifica o SHA-256 do arquivo antes de o extrair. A imagem testada inclui um jogo chamado `go`. O [passo final](openai-path.sh) procura uma pasta gravável no PATH para criar uma ligação ao executável.
- O instalador verifica o SHA-256 antes de executar a CLI, testa o perfil embutido e recusa substituir um executável diferente. A pasta de compilação, o compilador descarregado e as caches são temporários. Para atualizar, preparar uma imagem nova e validar antes de trocar de versão.

## Verificação numa tarefa nova

Usar uma sessão nova em cada ambiente. Definir `f=/usr/local/bin/fleet` na Anthropic ou `f=/workspace/.lab-tools/bin/fleet` no Codex. O RC33 voltou a confirmar que o Codex requer o caminho completo. Comparar o SHA-256 com `images.fleetSha256` do manifesto da versão, igual ao `bin/fleet` do pacote `linux-amd64`, e o perfil com `profile`.

```sh
set -eu
test -x "$f"
python3 -IB - "$f" <<'PY'
import hashlib, json, sqlite3, subprocess, sys
f = sys.argv[1]
# O primeiro arranque na Anthropic compila e substitui o lançador. Só depois se calcula o resumo.
p = json.loads(subprocess.check_output([f, "profile", "show", "default", "--json"]))
print(json.dumps({"fleetSha256": hashlib.sha256(open(f, "rb").read()).hexdigest(),
                  "profile": p["data"]["digest"], "sqlite": sqlite3.sqlite_version}))
PY
command -v fleet >&2 || echo FLEET_ABSOLUTE_PATH_ONLY >&2
```

Guardar a linha JSON num ficheiro e passá-la a [`compare --image`](../../docs/install.md#comparar-máquinas-e-imagens).

A instalação cobre a CLI e os ficheiros embutidos. Não instala adaptadores externos, o Agent Home ou um serviço de gestão. Não configura credenciais, VPN, permissões entre ambientes ou replicação.

## Primeiro arranque com T3 na Anthropic

O manifesto de RC33.2 inclui `scripts.anthropic.launcherSha256` e `installerSha256`. Copiar estes dois campos da **versão carregada** para `image` na [configuração do adaptador](../../adapters/anthropic/README.md). O adaptador verifica ambos antes de executar o lançador. No primeiro uso a compilação decorre sob bloqueio e sem proxy. Em cada verificação exige o mesmo executável e perfil.

Para incluir o T3 0.1.16 durante a preparação, usar o SHA-256 revisto de `first-use.sh` como terceiro argumento. O gerador imprime o tamanho e o SHA-256 da variante. Registar o novo resumo separadamente e manter os mesmos blocos e pins da versão base.

```sh
python3 -IB scripts/images/with_t3.py "$img/first-use.sh" "$img/first-use-t3.sh" "$sha_first_use"
```

Permitir também `github.com` e `release-assets.githubusercontent.com` para o arquivo oficial. O ensaio real usou esta variante sobre RC33.1.

## Canal instalado na imagem

[with_channel.py](with_channel.py) acrescenta o executor do canal aos dois scripts e passa mais fontes para as variáveis. Lê a pasta com `images.json` e escreve noutra. Substitui os passos `first_use.py` e `with_t3.py` nesta variante. [receiver.py](receiver.py) recebe os pedidos em cada destino e [channel_operator.py](channel_operator.py) abre, fecha e revoga cada geração. Seguir o [guia do canal](../../docs/image-channel.md).

## Executor de disponibilidade no Codex

O modo `overlay` da RC65 acrescenta o executor assinado à receita original verificada do laboratório `7b118578`. Permite escolher os dois destinos HTTPS ao autorizar cada lançamento. A chave privada de aprovação fica no coordenador.

[with_availability.py](with_availability.py) acrescenta, só a pedido, o executor da medição de disponibilidade ao script do Codex. Fixa a versão, o resumo e os destinos. Instala sem iniciar nada e recusa o arranque autónomo, que o fornecedor não documenta. Seguir o guia da RC64.

## Variante histórica do RC21

O [gerador da variante](with_t3.py) requer, por omissão, o instalador Anthropic de 60 590 bytes da imagem verificada. Um terceiro argumento aceita o SHA-256 revisto de outro `anthropic.sh`, retirado de `images.json`. O total continua limitado a 64 000 bytes. Não se deve executar o instalador de uma imagem no computador do operador. Usar uma pasta privada e um novo ficheiro de saída.

```sh
umask 077
python3 -B scripts/images/with_t3.py "$out/anthropic.sh" "$out/anthropic-t3.sh"
bash -n "$out/anthropic-t3.sh"
```

O resultado tem 61 420 bytes e SHA-256 `6c3272ff93c29efbe7192364094a7ab0b44b600495ced19ac446426b22d8de2c`. O script para se o caminho do T3 já existir. Verifica o arquivo oficial de Linux x64 antes de extrair o T3 0.1.16 em `/opt/fleet-t3-0.1.16` e criar a ligação em `/usr/local/bin/t3`. Só inicia o servidor quando o controlador pedir a preparação da sessão.

A variante usa um ambiente pessoal separado sem repositório, segredos ou variáveis. A lista de rede limitada inclui apenas as três origens da compilação e `github.com` e `release-assets.githubusercontent.com`. A permissão genérica de gestores de pacotes fica desmarcada. A gravação do formulário não comprova instalação. Consultar a prova RC21 para o resultado efetivo.
