#!/bin/sh
# O script das chaves: diz à app que pools há, onde está a API de gestão de cada
# um e a sua chave de gestão, esta com escrita escondida.
#
#   scripts/keys.sh setup           a primeira configuração: propõe os nomes que o
#                                   CLI de gestão já tem, se os houver e só com um
#                                   «sim», ou pergunta por eles
#   scripts/keys.sh setup NOME...   os mesmos passos com estes pools, por esta ordem
#   scripts/keys.sh setup --import-cli
#                                   os nomes do CLI, sem perguntar se servem
#   scripts/keys.sh add NOME        junta um pool no fim
#   scripts/keys.sh edit [NOME...]  muda o endereço, o esquema, a porta ou a chave
#   scripts/keys.sh rename VELHO NOVO
#   scripts/keys.sh remove NOME     retira o pool e a sua chave deste Mac
#   scripts/keys.sh list            os pools e se têm chave; nunca a chave
#   scripts/keys.sh                 setup inicial ou edit dos pools guardados
#   scripts/keys.sh --legacy        os três pools de origem (`personal`, `work` e
#                                   `studio`), sem perguntar pelo esquema; com
#                                   outros pools guardados, o mesmo que `edit`
#   scripts/keys.sh --keep-stored   a instalação por cima: não pergunta nada e
#                                   deixa as chaves e as definições como estão;
#                                   sem nada guardado, o mesmo que `setup`
#
# - As chaves ficam num só item do Keychain, com o serviço
#   `org.cpa-management.quotas`. O conteúdo do item é uma linha, com uma
#   entrada por pool separada por um espaço: `alpha=<chave> beta=<chave>`. É a
#   app que o lê (`ManagementKeysItem`).
# - O resto fica no ficheiro de definições, em
#   `~/Library/Application Support/CPA Management v3 Quotas/settings.json`: por pool,
#   `address`, `port`, `scheme` (`https` ou `http`) e `order`, a contar do zero.
#   Uma entrada sem `scheme`, de uma versão anterior, é HTTP. Não são segredo, mas
#   são dados da instalação: ficam fora do repositório.
# - Do CLI só se leem os nomes dos pools, em `~/.config/cpa-management/config.json`.
#   O CLI não é preciso, e nenhum ficheiro para que essa configuração aponte se abre.
#
# Uma chave nunca é impressa, registada nem escrita num ficheiro, e nunca passa
# pelos argumentos de um comando, onde outro processo a podia ler: vai ao
# `security` pela entrada, em hexadecimal. Também não entra num here-document,
# que a shell escreve num ficheiro temporário.
#
# Uma chave guardada só segue para outro endereço, esquema ou porta com um «sim».
#
# Uma resposta vazia mantém o que já estava guardado. Nada se guarda antes de
# as respostas estarem todas dadas e conferidas.

# Um `sh -x` escreveria as chaves: o rasto fica desligado.
set +x
set -eu
umask 077
# Os padrões leem bytes, seja qual for a língua do terminal.
LC_ALL=C
export LC_ALL

SERVICE="org.cpa-management.quotas"
ACCOUNT="management-keys"
folder="$HOME/Library/Application Support/CPA Management v3 Quotas"
settings="$folder/settings.json"
change_log="$folder/change-log.json"
installed_app="$HOME/Applications/CPA Management v3 Quotas.app"
cli_config="$HOME/.config/cpa-management/config.json"
newline='
'

fail() {
    echo "keys.sh: $1" >&2
    exit 1
}

usage() {
    cat >&2 <<'EOF'
usage: keys.sh [--keep-stored | --legacy]
       keys.sh setup [--import-cli | NAME...]
       keys.sh add NAME
       keys.sh edit [NAME...]
       keys.sh rename OLD NEW
       keys.sh remove NAME
       keys.sh list
EOF
    exit 64
}

# O terminal volta a mostrar o que se escreve, aconteça o que acontecer.
saved_terminal=""
restore_terminal() {
    [ -z "$saved_terminal" ] || stty "$saved_terminal" 2>/dev/null || true
}
# As definições escrevem-se primeiro ao lado: se a troca falhar, o ficheiro
# provisório não fica na pasta da app.
new_settings=""
clean_up() {
    restore_terminal
    [ -z "$new_settings" ] || rm -f "$new_settings"
}
trap clean_up EXIT
trap 'exit 130' INT TERM
# Fechar o terminal e o Ctrl-\ também passam pela limpeza.
trap 'exit 129' HUP
trap 'exit 131' QUIT

# ---------------------------------------------------------------------------
# As perguntas.

# Lê uma linha para `reply`. O fim da entrada não é uma resposta vazia: para, sem
# guardar nada.
read_reply() {
    IFS= read -r reply || [ -n "$reply" ] || fail "the answers ended before the last question; nothing was stored"
}

# Pergunta e deixa a resposta em `reply`.
ask() {
    printf '%s' "$1" >&2
    read_reply
}

# Pergunta com escrita escondida e deixa a resposta em `reply`.
ask_hidden() {
    printf '%s' "$1" >&2
    if [ -t 0 ]; then
        saved_terminal=$(stty -g)
        stty -echo
        read_reply
        restore_terminal
        saved_terminal=""
        printf '\n' >&2
    else
        read_reply
    fi
}

# Pergunta de sim ou não: só um «y» ou um «yes» é um sim.
confirm() {
    ask "$1 [y/N]: "
    case $reply in
    y | Y | yes | YES | Yes) return 0 ;;
    *) return 1 ;;
    esac
}

# ---------------------------------------------------------------------------
# Os nomes, os endereços e as portas.

# Um nome de pool, como o CLI e a app o aceitam: `[a-z][a-z0-9-]*`.
is_pool_name() {
    case $1 in
    [a-z]*) ;;
    *) return 1 ;;
    esac
    case $1 in
    *[!a-z0-9-]*) return 1 ;;
    esac
}

require_pool_name() {
    is_pool_name "$1" ||
        fail "a pool name has only lower-case letters, digits and hyphens, and starts with a letter; nothing was stored"
}

# O nome como a app o escreve (`Pool.name`): «personal» é «Personal».
shown_name() {
    rest=${1#?}
    printf '%s%s' "$(printf '%s' "${1%"$rest"}" | tr '[:lower:]' '[:upper:]')" "$rest"
}

# Os nomes de uma lista, para uma frase: «alpha, beta».
listed() {
    text=""
    for word in $1; do text="$text${text:+, }$word"; done
    printf '%s' "$text"
}

# Uma palavra está numa lista separada por espaços.
includes() {
    case " $1 " in
    *" $2 "*) return 0 ;;
    *) return 1 ;;
    esac
}

is_port() {
    case $1 in
    '' | 0* | *[!0-9]* | ??????*) return 1 ;;
    esac
    [ "$1" -le 65535 ]
}

# Só um nome ou um IP: sem esquema, sem porta e sem caminho. Dois ou mais sinais
# de dois pontos são um IPv6; um só é a porta no sítio errado.
is_address() {
    case $1 in
    '' | *[!A-Za-z0-9.:-]*) return 1 ;;
    *:*:*) ;;
    *:*) return 1 ;;
    esac
}

# Um endereço a que o macOS deixa a app ligar-se em HTTP simples: um IP, um nome
# sem domínio ou um nome `.local`.
is_local_address() {
    case $1 in
    *:* | *.local) return 0 ;;
    *[!0-9.]*.* | *.*[!0-9.]*) return 1 ;;
    esac
}

# O endereço da API de gestão, para uma mensagem.
endpoint() {
    case $2 in
    *:*) printf '%s://[%s]:%s' "$1" "$2" "$3" ;;
    *) printf '%s://%s:%s' "$1" "$2" "$3" ;;
    esac
}

# ---------------------------------------------------------------------------
# O que está guardado. As definições ficam em `rows`, uma linha por pool e pela
# ordem deles: `nome esquema endereço porta`. As chaves ficam em `keys`, na forma
# do item do Keychain. `original` e `stored` são o que se leu, tal como estava.

rows=""
original=""
keys=""
stored=""

json_value() {
    printf '%s' "$document" | plutil -extract "$1" raw -o - - 2>/dev/null
}

json_type() {
    printf '%s' "$document" | plutil -type "$1" - 2>/dev/null
}

refuse_settings() {
    fail "cannot read the pool settings in $settings; correct the file, or move it away and run scripts/keys.sh setup"
}

# Uma entrada que não se percebe trava o script: gravar por cima perdia-a.
read_settings() {
    [ -e "$settings" ] || [ -L "$settings" ] || return 0
    original=$(cat "$settings" 2>/dev/null) || refuse_settings
    # O `plutil` não dá as chaves da raiz: o documento vai dentro de outro.
    document="{\"root\":$original}"
    [ "$(json_type root)" = dictionary ] || refuse_settings
    names=$(json_value root) || refuse_settings
    [ -n "$names" ] || return 0
    table=""
    while IFS= read -r id; do
        is_pool_name "$id" || refuse_settings
        [ "$(json_type "root.$id")" = dictionary ] || refuse_settings
        [ "$(json_type "root.$id.address")" = string ] || refuse_settings
        address=$(json_value "root.$id.address")
        is_address "$address" || refuse_settings
        [ "$(json_type "root.$id.port")" = integer ] || refuse_settings
        port=$(json_value "root.$id.port")
        is_port "$port" || refuse_settings
        scheme=http
        [ -z "$(json_type "root.$id.scheme")" ] || scheme=$(json_value "root.$id.scheme")
        case $scheme in
        http | https) ;;
        *) refuse_settings ;;
        esac
        # Sem `order`, a ordem fixa que a app tinha, e depois os outros pelo nome.
        order=999999999
        case $(json_type "root.$id.order") in
        '') ;;
        integer) order=$(json_value "root.$id.order") ;;
        *) refuse_settings ;;
        esac
        case $order in
        *[!0-9]*) refuse_settings ;;
        esac
        case $id in
        personal) rank=0 ;;
        work) rank=1 ;;
        studio) rank=2 ;;
        *) rank=3 ;;
        esac
        table="$table$order $rank $id $scheme $address $port$newline"
    done <<EOF
$names
EOF
    rows=$(printf '%s' "$table" | sort -k1,1n -k2,2n -k3,3 | sed 's/^[0-9]* [0-9]* //')
}

# Lê o item do Keychain para `found`. O `security` criou o item, por isso lê-o sem
# pedir acesso. Só um item que não existe (44), ou um Mac sem `security` (127),
# conta como não haver chaves: com o Keychain trancado, por exemplo, gravar por
# cima perdia as que lá estão.
read_item() {
    status=0
    found=$(security find-generic-password -s "$SERVICE" -a "$ACCOUNT" -w 2>/dev/null) || status=$?
    case $status in
    0) ;;
    44 | 127) found="" ;;
    *) return 1 ;;
    esac
}

read_stored() {
    read_settings
    read_item || fail "could not read the management keys in the Keychain (security ended with status $status); nothing was changed"
    stored=$found
    keys=$found
    found=""
    original_names=$(pool_names)
}

# Os nomes dos pools com definições, pela ordem deles.
pool_names() {
    text=""
    while read -r id _; do text="$text${text:+ }$id"; done <<EOF
$rows
EOF
    printf '%s' "$text"
}

# As definições de um pool em `scheme`, `address` e `port`; vazias quando não as tem.
read_row() {
    scheme="" address="" port=""
    while read -r id row_scheme row_address row_port; do
        [ "$id" = "$1" ] || continue
        scheme=$row_scheme address=$row_address port=$row_port
    done <<EOF
$rows
EOF
}

# Troca a linha de um pool pela dada, no mesmo lugar, ou junta-a no fim. Com uma
# linha vazia, retira-a.
put_row() {
    text="" replaced=no
    while IFS= read -r row; do
        [ -n "$row" ] || continue
        if [ "${row%% *}" = "$1" ]; then
            row=$2
            replaced=yes
        fi
        [ -z "$row" ] || text="$text${text:+$newline}$row"
    done <<EOF
$rows
EOF
    [ "$replaced" = yes ] || [ -z "$2" ] || text="$text${text:+$newline}$2"
    rows=$text
}

# A chave de um pool, para quem a recolhe numa variável.
key_of() {
    set -f
    for entry in $keys; do
        case $entry in
        "$1"=*) printf '%s' "${entry#*=}" ;;
        esac
    done
    set +f
}

# Troca a entrada de um pool nas chaves pela dada (`nome=chave`), no mesmo lugar,
# ou junta-a no fim. Com uma entrada vazia, retira-a.
put_key() {
    text="" replaced=no
    set -f
    for entry in $keys; do
        case $entry in
        "$1"=*)
            [ "$replaced" = no ] || continue
            entry=$2
            replaced=yes
            ;;
        esac
        text="$text${text:+${entry:+ }}$entry"
    done
    set +f
    [ "$replaced" = yes ] || [ -z "$2" ] || text="$text${text:+ }$2"
    keys=$text
    text="" entry=""
}

# Os nomes que têm chave.
names_with_key() {
    text=""
    set -f
    for entry in $keys; do
        case $entry in
        *=*) text="$text${text:+ }${entry%%=*}" ;;
        esac
    done
    set +f
    printf '%s' "$text"
}

# Os nomes com chave, como as mensagens os escrevem.
shown_names_with_key() {
    shown=""
    for with_key in $(names_with_key); do shown="$shown${shown:+, }$(shown_name "$with_key")"; done
    printf '%s' "$shown"
}

# ---------------------------------------------------------------------------
# Guardar.

# Os pools que deixam de ser quem eram (outro nome, outro endereço ou nenhum): uma
# ação a meio num deles já não se podia rever.
moved=""
# Os que têm outra chave noutro endereço: a antiga não pode chegar ao endereço
# novo, nem a nova ao antigo.
rekeyed=""

# Uma ação do registo de alterações sem desfecho, que a app ainda dá a rever. Uma
# reautenticação nunca fica a meio.
refuse_midway() {
    [ -e "$change_log" ] || [ -L "$change_log" ] || return 0
    [ "$(plutil -type entries "$change_log" 2>/dev/null)" = array ] ||
        fail "cannot read the change log, which may hide an action left midway; nothing was changed"
    count=$(plutil -extract entries raw -o - "$change_log" 2>/dev/null)
    index=0
    while [ "$index" -lt "$count" ]; do
        entry="entries.$index"
        index=$((index + 1))
        [ "$(plutil -extract "$entry.pool" raw -o - "$change_log" 2>/dev/null)" = "$1" ] || continue
        [ "$(plutil -type "$entry.outcome" "$change_log" 2>/dev/null)" != dictionary ] || continue
        [ "$(plutil -extract "$entry.action" raw -o - "$change_log" 2>/dev/null)" != reauthenticate ] || continue
        fail "$(shown_name "$1") has an action left midway; review it in CPA Quotas, then run this again; nothing was changed"
    done
}

# Escreve o ficheiro inteiro de uma vez.
write_settings() {
    mkdir -p "$folder" && chmod 700 "$folder" || return 1
    new_settings="$folder/.settings.json.$$"
    printf '%s\n' "$1" >"$new_settings" && mv -f "$new_settings" "$settings" || return 1
    new_settings=""
}

# As definições em JSON, com a ordem a contar do zero.
settings_body() {
    body="" position=0
    while read -r id row_scheme row_address row_port; do
        [ -n "$id" ] || continue
        body="$body${body:+,}
  \"$id\": {\"address\": \"$row_address\", \"port\": $row_port, \"scheme\": \"$row_scheme\", \"order\": $position}"
        position=$((position + 1))
    done <<EOF
$rows
EOF
    printf '{%s\n}' "$body"
}

# Põe no Keychain o conteúdo dado e confere-o. O comando vai pela entrada do
# `security`, com o conteúdo em hexadecimal: a chave não passa pelos argumentos de
# nenhum processo. Sem chaves, o item sai.
store_item() {
    if [ -z "$1" ]; then
        security delete-generic-password -s "$SERVICE" -a "$ACCOUNT" >/dev/null 2>&1 || true
    else
        hex=$(printf '%s' "$1" | od -An -v -tx1 | tr -d ' \n')
        # O `security` lê linhas de 4096 bytes e corta o resto, que tomaria por
        # outro comando: nunca se lhe dá uma chave cortada.
        [ ${#hex} -le 3900 ] || return 1
        printf 'add-generic-password -U -s %s -a %s -X %s\n' "$SERVICE" "$ACCOUNT" "$hex" |
            security -i >/dev/null 2>&1 || true
        hex=""
    fi
    read_item || return 1
    [ "$found" = "$1" ] || return 1
    found=""
}

# Algo falhou a meio: volta ao que estava, primeiro as definições.
undo() {
    if [ -n "$original" ]; then
        write_settings "$original" || fail "$1, and the earlier pool settings could not be put back; run scripts/keys.sh list"
    else
        rm -f "$settings"
    fi
    if ! { read_item && [ "$found" = "$stored" ]; }; then
        store_item "$stored" || fail "$1, and the earlier keys could not be put back; run scripts/keys.sh list"
    fi
    fail "$1; the earlier pools and keys stay as they were"
}

# Guarda `rows` e `keys`. Entre as duas escritas a app pode ler: por isso uma
# chave que muda com o endereço sai primeiro, e só entra com o endereço novo já
# no lugar. Uma interrupção deixa, no pior caso, um pool sem chave.
commit() {
    for pool in $moved; do refuse_midway "$pool"; done
    [ $((${#keys} * 2)) -le 3900 ] ||
        fail "the management keys together are too long for one Keychain item; nothing was changed"
    # Outra corrida deste script pode ter gravado enquanto esta perguntava.
    now=""
    [ ! -e "$settings" ] || now=$(cat "$settings" 2>/dev/null) || refuse_settings
    if ! { [ "$now" = "$original" ] && read_item && [ "$found" = "$stored" ]; }; then
        fail "the stored pools changed while this was open; nothing was changed; run it again"
    fi

    final=$keys
    keys=$stored
    for pool in $rekeyed; do put_key "$pool" ""; done
    without=$keys
    keys=$final
    final=""
    if [ "$without" != "$stored" ]; then
        store_item "$without" || undo "the Keychain did not store the management keys"
    fi
    write_settings "$(settings_body)" || undo "could not write the pool settings"
    if [ "$keys" != "$without" ]; then
        store_item "$keys" || undo "the Keychain did not store the management keys"
    fi

    echo "keys.sh: wrote the pool addresses to $settings" >&2
    if [ -z "$keys" ] && [ -z "$stored" ]; then
        echo "keys.sh: no management key given; nothing stored in the Keychain" >&2
    elif [ -z "$keys" ]; then
        echo "keys.sh: no management key is left in the Keychain" >&2
    elif [ "$keys" = "$stored" ]; then
        echo "keys.sh: the management keys in the Keychain stay as they were ($(shown_names_with_key))" >&2
    else
        echo "keys.sh: stored the management keys in the Keychain ($(shown_names_with_key))" >&2
    fi
    # A app lê a lista dos pools ao arrancar, e o resto em cada consulta.
    if [ "$(pool_names)" != "$original_names" ] && [ -d "$installed_app" ]; then
        echo "keys.sh: the list of pools changed; if CPA Quotas is open, quit it and open it again" >&2
    fi
}

# ---------------------------------------------------------------------------
# Os comandos.

# Pede o endereço, a porta e a chave de um pool. Com `full`, o endereço é
# obrigatório e pergunta-se também pelo esquema, HTTPS num pool novo; com `brief`,
# como o script sempre perguntou, um pool pode ficar de fora e um novo é HTTP.
configure_pool() {
    pool=$1
    name=$(shown_name "$pool")
    read_row "$pool"
    key=$(key_of "$pool")
    before=""
    [ -z "$address" ] || before=$(endpoint "$scheme" "$address" "$port")

    echo "$name" >&2

    ask "  Address${address:+ [$address]}: "
    [ -z "$reply" ] || address=$reply
    case $address in
    '') [ "$2" = brief ] || fail "$name needs an address; nothing was stored" ;;
    *:*:*) ;;
    *[!A-Za-z0-9.:-]*) ;;
    *:*) fail "the address of $name must not include the port" ;;
    esac
    [ -z "$address" ] || is_address "$address" ||
        fail "the address of $name must be a host name or an IP address"

    after=""
    if [ -n "$address" ]; then
        if [ "$2" = brief ]; then
            : "${scheme:=http}"
        else
            : "${scheme:=https}"
            ask "  Scheme, https or http [$scheme]: "
            [ -z "$reply" ] || scheme=$reply
            case $scheme in
            http | https) ;;
            *) fail "the scheme of $name must be https or http" ;;
            esac
            [ -n "$port" ] || [ "$scheme" = http ] || port=443
        fi
        ask "  Port${port:+ [$port]}: "
        [ -z "$reply" ] || port=$reply
        is_port "$port" || fail "the port of $name must be a number from 1 to 65535"
        after=$(endpoint "$scheme" "$address" "$port")
        put_row "$pool" "$pool $scheme $address $port"
        if [ "$scheme" = http ] && ! is_local_address "$address"; then
            echo "  Note: macOS blocks plain HTTP to a full domain name; $name will not answer the app" >&2
        fi
    fi

    changed=no
    if [ "$after" != "$before" ]; then
        changed=yes
        [ -z "$before" ] || moved="$moved $pool"
    fi

    if [ -z "$key" ]; then
        ask_hidden "  Management key (hidden; Enter leaves $name without one): "
    elif [ "$changed" = no ]; then
        ask_hidden "  Management key (hidden; Enter keeps the stored one): "
    else
        ask_hidden "  Management key (hidden; Enter asks about the stored one): "
    fi
    # Só ASCII visível, sem espaços: é o que separa as chaves no item.
    case $reply in
    *[!!-~]*) fail "the management key of $name has a space or a character outside visible ASCII" ;;
    esac
    if [ -n "$reply" ]; then
        [ "$changed" = no ] || [ -z "$key" ] || rekeyed="$rekeyed $pool"
        put_key "$pool" "$pool=$reply"
        reply=""
    elif [ -n "$key" ] && [ "$changed" = yes ]; then
        confirm "  Send the stored key of $name to $after from now on?" ||
            fail "the stored key of $name was not confirmed for its new address; nothing was changed"
    fi
    key=""
}

# Os nomes dos pools na configuração do CLI, para `names`. Uma configuração de
# servidor tem uma lista de objetos e uma de cliente uma lista de nomes. Nada mais
# se lê: nem o servidor, nem os caminhos das configurações e dos Keepers.
read_cli_names() {
    names=""
    [ "$(plutil -type pools "$cli_config" 2>/dev/null)" = array ] || return 1
    count=$(plutil -extract pools raw -o - "$cli_config" 2>/dev/null)
    index=0
    while [ "$index" -lt "$count" ]; do
        path="pools.$index"
        index=$((index + 1))
        [ "$(plutil -type "$path" "$cli_config" 2>/dev/null)" != dictionary ] || path="$path.name"
        [ "$(plutil -type "$path" "$cli_config" 2>/dev/null)" = string ] || return 1
        name=$(plutil -extract "$path" raw -o - "$cli_config" 2>/dev/null)
        is_pool_name "$name" && ! includes "$names" "$name" || return 1
        names="$names${names:+ }$name"
    done
    [ -n "$names" ]
}

# Confere uma lista de nomes escrita por alguém e deixa-a em `names`.
check_names() {
    names=""
    for name in "$@"; do
        require_pool_name "$name"
        ! includes "$names" "$name" || fail "the pool $name is named twice; nothing was stored"
        names="$names${names:+ }$name"
    done
    [ -n "$names" ] || fail "no pool named; nothing was stored"
}

# Os pools dados ficam primeiro, por essa ordem. Um pool guardado que não se deu
# fica a seguir, como estava: só `remove` retira um.
setup() {
    names=""
    if [ "${1:-}" = --import-cli ]; then
        [ $# -eq 1 ] || usage
        read_cli_names || fail "found no usable pool names in $cli_config; nothing was stored"
        echo "keys.sh: pool names from the CPA Management CLI: $(listed "$names")" >&2
    elif [ $# -gt 0 ]; then
        check_names "$@"
    elif [ -e "$cli_config" ]; then
        if read_cli_names; then
            echo "The CPA Management CLI on this Mac lists these pools: $(listed "$names")" >&2
            confirm "Use these names, in this order? Only the names are imported" || names=""
        else
            names=""
            echo "keys.sh: found no usable pool names in $cli_config" >&2
        fi
    fi
    kept=$(pool_names)
    if [ -z "$names" ]; then
        ask "Pool names, in order, separated by spaces${kept:+ [$kept]}: "
        set -f
        # shellcheck disable=SC2086 # Uma palavra por nome.
        check_names ${reply:-$kept}
        set +f
    fi

    chosen=$names
    for pool in $chosen; do configure_pool "$pool" full; done
    sorted=""
    others=""
    for pool in $chosen $kept; do
        ! includes "$sorted" "$pool" || continue
        sorted="$sorted $pool"
        includes "$chosen" "$pool" || others="$others $pool"
    done
    text=""
    for pool in $sorted; do
        read_row "$pool"
        text="$text${text:+$newline}$pool $scheme $address $port"
    done
    rows=$text
    commit
    [ -z "$others" ] ||
        echo "keys.sh: also kept: $(listed "$others"); to drop one, run scripts/keys.sh remove NAME" >&2
}

add() {
    require_pool_name "$1"
    ! includes "$(pool_names)" "$1" || fail "the pool $1 already exists; to change it, run scripts/keys.sh edit $1"
    configure_pool "$1" full
    commit
}

edit() {
    kept=$(pool_names)
    if [ $# -gt 0 ]; then
        check_names "$@"
        for name in $names; do
            includes "$kept" "$name" || fail "there is no pool $name; nothing was changed"
        done
    else
        names=$kept
    fi
    [ -n "$names" ] || fail "there are no pools to edit; run scripts/keys.sh setup"
    chosen=$names
    for pool in $chosen; do configure_pool "$pool" full; done
    commit
}

# A chave acompanha o pool: o endereço é o mesmo.
rename() {
    require_pool_name "$1"
    require_pool_name "$2"
    includes "$(pool_names)" "$1" || fail "there is no pool $1; nothing was changed"
    if includes "$(pool_names) $(names_with_key)" "$2"; then
        fail "the pool $2 already exists, or still has a key in the Keychain; nothing was changed"
    fi
    read_row "$1"
    put_row "$1" "$2 $scheme $address $port"
    key=$(key_of "$1")
    [ -z "$key" ] || put_key "$1" "$2=$key"
    key=""
    moved=$1
    commit
    echo "keys.sh: renamed $1 to $2" >&2
}

remove() {
    require_pool_name "$1"
    includes "$(pool_names) $(names_with_key)" "$1" || fail "there is no pool $1; nothing was changed"
    # Antes de perguntar; ao gravar confere-se outra vez.
    refuse_midway "$1"
    confirm "Remove $(shown_name "$1") and its management key from this Mac? The CPA server stays as it is" ||
        fail "not confirmed; nothing was changed"
    put_row "$1" ""
    put_key "$1" ""
    moved=$1
    commit
    echo "keys.sh: removed $1" >&2
}

list() {
    with_key=$(names_with_key)
    kept=$(pool_names)
    [ -n "$kept$with_key" ] || echo "keys.sh: no pools stored; run scripts/keys.sh setup" >&2
    for pool in $kept; do
        read_row "$pool"
        state="no key"
        ! includes "$with_key" "$pool" || state="key stored"
        printf '%s  %s  %s\n' "$pool" "$(endpoint "$scheme" "$address" "$port")" "$state"
    done
    for pool in $with_key; do
        includes "$kept" "$pool" || printf '%s  no address  key stored\n' "$pool"
    done
}

# Compatibilidade explícita: os três pools de origem, os guardados primeiro. Com um pool de
# outro nome guardado, os que lá estão.
review() {
    kept=$(pool_names)
    for pool in $kept; do
        case $pool in
        personal | work | studio) ;;
        *)
            edit "$@"
            return 0
            ;;
        esac
    done
    chosen=$kept
    for pool in personal work studio; do
        includes "$chosen" "$pool" || chosen="$chosen $pool"
    done
    for pool in $chosen; do configure_pool "$pool" brief; done
    commit
}

command=${1:-}
[ $# -eq 0 ] || shift
case $command in
'' | list) [ $# -eq 0 ] || usage ;;
--legacy) [ $# -eq 0 ] || usage; command=review ;;
--keep-stored)
    [ $# -eq 0 ] || usage
    # A instalação por cima mantém o que a app guardou: nem o Keychain se lê.
    # Sem ficheiro de definições, que este script escreve sempre, não há nada
    # guardado para manter: pergunta, como numa primeira instalação.
    if [ -f "$settings" ]; then
        echo "keys.sh: install over: the stored management keys and pool addresses stay as they are" >&2
        echo "keys.sh: to change them, run scripts/keys.sh edit" >&2
        exit 0
    fi
    command=setup
    ;;
add | remove) [ $# -eq 1 ] || usage ;;
rename) [ $# -eq 2 ] || usage ;;
setup | edit)
    # O único argumento que não é um nome: outro escreve-se mal, não se guarda.
    case "${1:-}" in
    --import-cli) [ "$command" = setup ] || usage ;;
    -*) usage ;;
    esac
    ;;
*) usage ;;
esac

read_stored
if [ -z "$command" ]; then
    if [ -n "$(pool_names)" ]; then command=edit; else command=setup; fi
fi
"$command" "$@"
