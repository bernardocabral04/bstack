#!/bin/sh
# Constrói, monta, assina e instala «CPA Quotas» neste Mac.
#
#   scripts/install.sh assemble   constrói e monta o bundle assinado, sem instalar
#                                 nada, e regista de que commit saiu e a sua CDHash
#   scripts/install.sh install    instala o bundle já montado, o mesmo que se ensaiou:
#                                 confere que saiu do commit atual sem alterações e
#                                 que é o que a montagem assinou, corre o script das
#                                 chaves, verifica o contrato a partir dele, confere-o
#                                 outra vez, copia-o para ~/Applications, confere a
#                                 cópia e escreve o LaunchAgent. Não constrói nem
#                                 monta nada
#                                 Na primeira vez, o script das chaves pergunta que
#                                 pools há (`scripts/keys.sh setup`)
#   scripts/install.sh uninstall  retira deste Mac tudo o que a app guardou, sem
#                                 perguntar nada; para se o registo de alterações
#                                 tiver uma ação a meio ou não se conseguir ler
#   scripts/install.sh uninstall --anyway
#                                 o pedido explícito: mostra uma vez o estado
#                                 anterior que o registo tem e retira tudo
#
# Sem argumento, instala. Instalar neste Mac pede o consentimento do utilizador, e
# desinstalar é um gesto dele. A ordem é montar, ensaiar o bundle montado e só
# depois instalar: `install` instala esse bundle, e só a montagem constrói. A
# instalação exige uma montagem do commit atual, mas não sabe se o bundle foi
# ensaiado.
# Com a app já instalada é uma instalação por cima: troca a app e mantém as
# chaves, as definições, o registo de alterações e a memória dos avisos.
# A app não é publicada: a assinatura é ad hoc, sem App Sandbox e sem Hardened
# Runtime.

set -eu

APP_NAME="CPA Quotas"
# O nome do bundle instalado e da pasta da app no disco. É diferente do nome que
# se mostra, tal como o identificador, para esta app viver ao lado da app da
# Fleet, que se instala como «CPA Quotas.app», sem lhe tocar.
INSTALL_NAME="CPA Management v3 Quotas"
BUNDLE_ID="org.cpa-management.quotas"
EXECUTABLE="CPAQuotas"
VERSION="3.0.0"

root=$(cd "$(dirname "$0")/.." && pwd)
app="$root/.build/bundle/$APP_NAME.app"
installed_app="$HOME/Applications/$INSTALL_NAME.app"
# O processo da app instalada, e só dessa: não o de uma cópia montada noutro sítio.
installed_process="^$installed_app/Contents/MacOS/$EXECUTABLE"
# De que commit saiu o bundle montado, se a árvore estava sem alterações, e a
# CDHash com que a montagem o assinou.
assembled_from="$root/.build/bundle/assembled-from"
launchd_domain="gui/$(id -u)"
launch_agent="$HOME/Library/LaunchAgents/$BUNDLE_ID.plist"
# O ficheiro de comando que «Open Report» abre (`ReportOpener.commandFileName`).
REPORT_COMMAND_FILE="open-report.command"

# O ícone da aplicação, gerado a partir do desenho-mestre com as ferramentas do
# macOS: uma imagem por tamanho, juntas num `.icns`.
make_icon() {
    master="$root/scripts/app-icon.svg"
    iconset="$root/.build/bundle/AppIcon.iconset"
    rm -rf "$iconset"
    mkdir -p "$iconset"
    for size in 16 32 128 256 512; do
        double=$((size * 2))
        sips -s format png -z "$size" "$size" "$master" \
            --out "$iconset/icon_${size}x${size}.png" >/dev/null
        sips -s format png -z "$double" "$double" "$master" \
            --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
    done
    iconutil --convert icns --output "$1" "$iconset"
    rm -rf "$iconset"
}

# O ficheiro de comando de «Open Report»: corre o comando de relatório do CLI
# de gestão. O conteúdo é fixo, porque o caminho em `~/.local/bin` é fixo; a
# pasta pessoal só se resolve quando o terminal o corre. A app nunca o escreve.
write_report_command_file() {
    cat >"$1" <<'EOF'
#!/bin/sh
exec "$HOME/.local/bin/cpa-status"
EOF
    chmod 755 "$1"
}

# O commit do repositório; nada quando o git não responde.
current_commit() {
    git -C "$root" rev-parse HEAD 2>/dev/null || true
}

# «clean» sem nada por fazer commit, «dirty» com alterações, e «unknown» quando
# o git não responde.
tree_state() {
    if ! changes=$(git -C "$root" status --porcelain -- . 2>/dev/null); then
        echo unknown
    elif [ -z "$changes" ]; then
        echo clean
    else
        echo dirty
    fi
}

# A CDHash de um bundle assinado, como o `codesign` a mostra; nada quando não
# está assinado ou não existe. Cobre o executável, o `Info.plist` e o selo dos
# recursos: um bundle trocado e assinado outra vez, ad hoc, tem outra.
cdhash_of() {
    codesign --display --verbose=4 "$1" 2>&1 | sed -n 's/^CDHash=//p'
}

assemble() {
    # O que se monta é o que está agora no repositório: regista-se antes de
    # construir, e o registo só fica se a montagem chegar ao fim. Sem registo, a
    # instalação recusa o bundle que lá estiver.
    commit=$(current_commit)
    tree=$(tree_state)
    rm -f "$assembled_from"

    echo "== swift build"
    (cd "$root" && swift build --configuration release --product "$EXECUTABLE")
    binaries=$(cd "$root" && swift build --configuration release --show-bin-path)

    echo "== $APP_NAME.app"
    rm -rf "$app"
    mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
    cp "$binaries/$EXECUTABLE" "$app/Contents/MacOS/$EXECUTABLE"
    make_icon "$app/Contents/Resources/AppIcon.icns"
    write_report_command_file "$app/Contents/Resources/$REPORT_COMMAND_FILE"

    # `LSUIElement`: a app vive na barra de menus, sem ícone na Dock.
    # `NSAllowsLocalNetworking`: a API de gestão de um pool pode responder em
    # HTTP simples na rede privada. Esta exceção deixa passar um endereço IP, um
    # nome sem domínio e um nome `.local`, e mais nada: um pool com um nome
    # completo só responde em HTTPS.
    cat >"$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key>
    <string>$BUNDLE_ID</string>
    <key>CFBundleName</key>
    <string>$APP_NAME</string>
    <key>CFBundleDisplayName</key>
    <string>$APP_NAME</string>
    <key>CFBundleExecutable</key>
    <string>$EXECUTABLE</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
    <key>CFBundleVersion</key>
    <string>$VERSION</string>
    <key>LSMinimumSystemVersion</key>
    <string>26.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key>
        <true/>
    </dict>
</dict>
</plist>
EOF
    plutil -lint "$app/Contents/Info.plist" >/dev/null

    # Ad hoc, sem `--options runtime` (Hardened Runtime) e sem entitlements
    # (App Sandbox). Assina-se no fim, com tudo no sítio.
    codesign --force --sign - "$app"
    codesign --verify --strict "$app"
    cdhash=$(cdhash_of "$app")
    if [ -z "$cdhash" ]; then
        echo "install.sh: codesign gave no CDHash for $app" >&2
        exit 1
    fi
    # Ao lado do bundle, e não dentro: a assinatura fica como está.
    printf 'commit %s\ntree %s\ncdhash %s\n' "${commit:-unknown}" "$tree" "$cdhash" >"$assembled_from"
    echo "== Assembled $app"
    echo "== From commit ${commit:-unknown} ($tree), CDHash $cdhash"
}

# Um nome de objeto do git, ou uma CDHash: 40 ou 64 algarismos hexadecimais.
is_hash() {
    case $1 in
    '' | *[!0-9a-f]*) return 1 ;;
    esac
    [ ${#1} -eq 40 ] || [ ${#1} -eq 64 ]
}

# Lê o registo da montagem para `record_commit`, `record_tree` e
# `record_cdhash`. Falha quando está vazio ou estragado: só as três linhas que a
# montagem escreve, pela ordem dela, com valores que ela escreveria.
read_record() {
    record_commit=$(sed -n 's/^commit //p' "$assembled_from")
    record_tree=$(sed -n 's/^tree //p' "$assembled_from")
    record_cdhash=$(sed -n 's/^cdhash //p' "$assembled_from")
    [ "$record_commit" = unknown ] || is_hash "$record_commit" || return 1
    case $record_tree in
    clean | dirty | unknown) ;;
    *) return 1 ;;
    esac
    is_hash "$record_cdhash" || return 1
    [ "$(cat "$assembled_from")" = "$(printf 'commit %s\ntree %s\ncdhash %s' "$record_commit" "$record_tree" "$record_cdhash")" ]
}

# O que a primeira conferência viu: a de antes do `ditto` e a da cópia
# comparam-se com isto.
checked_commit=""
checked_cdhash=""
# A app instalada foi fechada para a troca: uma recusa depois disso di-lo.
quit_for_the_install=no

refuse_install() {
    echo "install.sh: not installed: $1" >&2
    if [ "$quit_for_the_install" = yes ]; then
        echo "install.sh: $(shown "$installed_app") is as it was, but the install quit it if it was open; open it again from there" >&2
    fi
    exit 1
}

# A instalação instala o bundle que a montagem deixou, o mesmo que se ensaiou. A
# primeira conferência corre antes de tudo, antes de perguntar as chaves, e a
# segunda imediatamente antes do `ditto`: recusa se não há bundle ou registo, se
# o registo está estragado, se o bundle saiu de outro commit ou de alterações
# por fazer commit, se mudou depois de assinado ou se não é o que a montagem
# assinou. A segunda recusa também se o bundle ou o registo mudaram desde a
# primeira, como depois de outra montagem noutro terminal.
check_assembled_bundle() {
    if [ ! -d "$app" ]; then
        refuse_install "there is no assembled bundle; run scripts/install.sh assemble, rehearse it, then install"
    fi
    if [ ! -f "$assembled_from" ]; then
        refuse_install "the assembled bundle has no record of its assembly, as after an assembly that did not finish; assemble again and rehearse the new bundle"
    fi
    if ! read_record; then
        refuse_install "the record of the assembled bundle is empty or damaged (.build/bundle/assembled-from); assemble again and rehearse the new bundle"
    fi
    now=$(current_commit)
    if [ "$record_commit" = unknown ] || [ "$record_tree" = unknown ] || [ -z "$now" ]; then
        refuse_install "git could not tell which commit the bundle was assembled from; assemble again in the repository and rehearse the new bundle"
    fi
    if [ "$record_tree" != clean ]; then
        refuse_install "the bundle was assembled from uncommitted changes; commit them, assemble again and rehearse the new bundle"
    fi
    if [ "$record_commit" != "$now" ]; then
        refuse_install "the bundle was assembled from commit $record_commit, and the repository is at $now; assemble again and rehearse the new bundle"
    fi
    if ! codesign --verify --strict "$app" 2>/dev/null; then
        refuse_install "the assembled bundle no longer matches its signature; assemble again and rehearse the new bundle"
    fi
    cdhash=$(cdhash_of "$app")
    if [ "$cdhash" != "$record_cdhash" ]; then
        refuse_install "the assembled bundle is not the one the assembly signed: its CDHash is ${cdhash:-unknown}, and the record has $record_cdhash; assemble again and rehearse the new bundle"
    fi
    if [ -z "$checked_cdhash" ]; then
        checked_commit=$record_commit
        checked_cdhash=$cdhash
    elif [ "$record_commit" != "$checked_commit" ] || [ "$cdhash" != "$checked_cdhash" ]; then
        refuse_install "the assembled bundle changed during the install: commit $checked_commit and CDHash $checked_cdhash when the install began, commit $record_commit and CDHash $cdhash now; nothing was copied; assemble again and rehearse the new bundle"
    fi
}

# Depois da cópia: a app instalada tem de conferir com a sua assinatura e ter a
# CDHash do bundle conferido. Se não, a cópia e o LaunchAgent saem, e nada fica
# instalado.
check_installed_copy() {
    copied=$(cdhash_of "$installed_app")
    if codesign --verify --strict "$installed_app" 2>/dev/null && [ "$copied" = "$checked_cdhash" ]; then
        return 0
    fi
    rm -rf "$installed_app"
    rm -f "$launch_agent"
    echo "install.sh: not installed: the copy in $(shown "$installed_app") does not match the assembled bundle: its CDHash is ${copied:-unknown}, and the bundle checked has $checked_cdhash; the copy and the LaunchAgent were removed, and $APP_NAME is not installed; run scripts/install.sh install again" >&2
    exit 1
}

# Para a app instalada, tenha sido arrancada pelo LaunchAgent ou à mão, e
# espera que saia: o bundle não se troca com ela a correr.
stop_installed_app() {
    launchctl bootout "$launchd_domain/$BUNDLE_ID" 2>/dev/null || true
    pkill -f "$installed_process" 2>/dev/null || true
    tries=0
    while launchctl print "$launchd_domain/$BUNDLE_ID" >/dev/null 2>&1 ||
        pgrep -f "$installed_process" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -gt 50 ]; then
            echo "install.sh: $APP_NAME is still running; quit it and run again" >&2
            exit 1
        fi
        sleep 0.2
    done
}

# O LaunchAgent só arranca a app no início de sessão (`RunAtLoad`). Não tem
# `KeepAlive`, por isso não a relança se for fechada, e não passa nenhum
# argumento de arranque.
write_launch_agent() {
    mkdir -p "$(dirname "$launch_agent")"
    rm -f "$launch_agent"
    plutil -create xml1 "$launch_agent"
    plutil -insert Label -string "$BUNDLE_ID" "$launch_agent"
    plutil -insert ProgramArguments -array "$launch_agent"
    plutil -insert ProgramArguments.0 -string "$installed_app/Contents/MacOS/$EXECUTABLE" "$launch_agent"
    plutil -insert RunAtLoad -bool true "$launch_agent"
    # Uma app com interface: sem os limites que o launchd põe a um serviço de fundo.
    plutil -insert ProcessType -string Interactive "$launch_agent"
    # Liga o LaunchAgent à app nos itens de início de sessão das Definições,
    # onde aparece com o nome dela.
    plutil -insert AssociatedBundleIdentifiers -string "$BUNDLE_ID" "$launch_agent"
    plutil -lint "$launch_agent" >/dev/null
}

# O script das chaves. A primeira instalação pergunta que pools há. Numa
# instalação por cima fica tudo como está guardado, e o utilizador não volta a
# escrever as chaves.
run_keys_script() {
    echo "== Management keys"
    if [ -d "$installed_app" ]; then
        "$root/scripts/keys.sh" --keep-stored
    else
        "$root/scripts/keys.sh" setup
    fi
}

# A verificação do contrato, a partir do bundle montado: o mesmo binário, com a
# mesma assinatura e o mesmo `Info.plist` da app que vai ser instalada. Um pool
# que foi lido e falha o contrato trava a instalação. Um pool sem chave, que não
# responde ou que não diz a versão só dá um aviso, e a verificação passa.
verify_contract() {
    echo "== Contract verification"
    status=0
    report=$("$app/Contents/MacOS/$EXECUTABLE" --verify-contract) || status=$?
    [ -z "$report" ] || printf '%s\n' "$report"
    [ "$status" -ne 0 ] || return 0

    failed=$(printf '%s\n' "$report" | sed -n 's/^Contract verification failed: //p')
    if [ "$status" -eq 1 ] && [ -n "$failed" ]; then
        echo "install.sh: not installed: $failed failed the contract" >&2
    else
        echo "install.sh: not installed: the contract verification ended with status $status" >&2
    fi
    exit 1
}

install() {
    check_assembled_bundle
    echo "== Installing the assembled bundle from commit $checked_commit, CDHash $checked_cdhash"
    run_keys_script
    verify_contract
    [ ! -d "$installed_app" ] || quit_for_the_install=yes
    stop_installed_app

    # Outra vez, imediatamente antes da cópia: as chaves e a verificação podem
    # ter levado minutos.
    check_assembled_bundle
    echo "== Installing in $installed_app"
    mkdir -p "$HOME/Applications"
    rm -rf "$installed_app"
    ditto "$app" "$installed_app"
    check_installed_copy

    echo "== LaunchAgent $launch_agent"
    write_launch_agent
    # Carregar o LaunchAgent arranca já a app, como no início de sessão.
    if ! launchctl bootstrap "$launchd_domain" "$launch_agent"; then
        echo "install.sh: $APP_NAME is installed, but macOS did not load its LaunchAgent." >&2
        echo "install.sh: check that it is not turned off in System Settings > General > Login Items." >&2
        exit 1
    fi
    echo "== Installed and launched $APP_NAME"
}

# ---------------------------------------------------------------------------
# A desinstalação (ADR 0015): uma só forma, que retira deste Mac tudo o que a app
# guardou e não pergunta nada. Antes de retirar seja o que for, e antes de fechar
# a app, confere o registo de alterações: uma ação por rever, ou um registo que
# não se consegue ler, trava-a. Nunca toca no CPA (não faz nenhum pedido a um
# pool), no CLI de gestão (`~/.local/bin`, `~/.config/cpa-management/`) nem no
# repositório (os produtos de build e `local/`, com a pasta do ensaio).

app_folder="$HOME/Library/Application Support/$INSTALL_NAME"
change_log="$app_folder/change-log.json"
# O item do Keychain com as chaves de gestão, como o script das chaves o
# guarda: o serviço é o identificador da app.
KEYCHAIN_ACCOUNT="management-keys"
# O que a app e o script das chaves escrevem na pasta da app: as definições, o
# registo de alterações, a memória dos avisos e os rascunhos que uma escrita
# interrompida pode deixar ao lado de cada um.
APP_FILES="settings.json change-log.json notification-memory.json .change-log.json.draft .notification-memory.json.draft"
# O que o macOS cria na Biblioteca sob o identificador da app (facto 25): as
# preferências e o que `system_paths` lista.
preferences="$HOME/Library/Preferences/$BUNDLE_ID.plist"
system_paths() {
    printf '%s\n' \
        "$HOME/Library/Caches/$BUNDLE_ID" \
        "$HOME/Library/HTTPStorages/$BUNDLE_ID" \
        "$HOME/Library/HTTPStorages/$BUNDLE_ID.binarycookies" \
        "$HOME/Library/Saved Application State/$BUNDLE_ID.savedState"
}

# Um caminho como a mensagem o mostra: a pasta pessoal fica `~`.
shown() {
    case $1 in
    "$HOME"/*) printf '~/%s' "${1#"$HOME"/}" ;;
    *) printf '%s' "$1" ;;
    esac
}

# Um valor do registo de alterações, pelo caminho das chaves (`entries.0.pool`).
log_value() {
    plutil -extract "$1" raw -o - "$change_log" 2>/dev/null
}

# O tipo de um valor do registo; nada quando não existe.
log_type() {
    plutil -type "$1" "$change_log" 2>/dev/null
}

# A hora de uma ação como a app a escreve: só a hora no próprio dia, o dia da
# semana até sete dias de distância e, mais longe, o dia e o mês.
action_time() {
    seconds=${1%%.*}
    # Do meio-dia de hoje ao meio-dia desse dia, arredondado: um dia com mudança
    # de hora tem 23 ou 25 horas.
    noon=$(date -j -f '%Y-%m-%d %H:%M:%S' "$(date -r "$seconds" +%Y-%m-%d) 12:00:00" +%s)
    today=$(date -j -f '%Y-%m-%d %H:%M:%S' "$(date +%Y-%m-%d) 12:00:00" +%s)
    if [ "$noon" -ge "$today" ]; then
        days=$(((noon - today + 43200) / 86400))
    else
        days=$(((noon - today - 43200) / 86400))
    fi
    # Os nomes dos dias e dos meses em inglês, seja qual for a língua do terminal.
    if [ "$days" -eq 0 ]; then
        LC_ALL=C date -r "$seconds" +%H:%M
    elif [ "$days" -ge -7 ] && [ "$days" -le 7 ]; then
        LC_ALL=C date -r "$seconds" '+%a %H:%M'
    else
        LC_ALL=C date -r "$seconds" '+%-d %b %H:%M'
    fi
}

# O nome de um pool como a app o escreve (`Pool.name`): «personal» é «Personal».
# Os pools são os que cada um configurou, e o registo pode ter um que já saiu:
# serve qualquer nome que a app leia, `[a-z][a-z0-9-]*`. Nada quando não o é. As
# letras vão por extenso porque, noutra língua, um intervalo apanha maiúsculas.
pool_name() {
    case $1 in
    '' | [!abcdefghijklmnopqrstuvwxyz]* | *[!abcdefghijklmnopqrstuvwxyz0123456789-]*) return 0 ;;
    esac
    rest=${1#?}
    printf '%s%s\n' "$(printf '%s' "${1%"$rest"}" | tr '[:lower:]' '[:upper:]')" "$rest"
}

provider_name() {
    case $1 in
    claude) echo Claude ;;
    codex) echo Codex ;;
    esac
}

# Confere o registo de alterações, como a app o lê (`ChangeLogFile`). Deixa em
# `log_state` `clear`, `midway` (há uma ação interrompida, ou em curso com a app
# aberta) ou `unreadable`, e em `midway_lines` e `previous_state` o que se diz
# de cada ação a meio. O registo lê-se inteiro, campo a campo: o que a app não
# conseguiria ler (um campo em falta, de outro tipo, ou um valor que esta versão
# não conhece) é um registo que não se consegue ler, nunca uma ação a menos,
# porque não se sabe o que esconde. Uma reautenticação nunca fica a meio: só
# regista o desfecho.
#
# Ler o registo pede uma chamada ao `plutil` por campo. Com o mesmo conteúdo da
# vez anterior (o mesmo `cksum`), fica o que se leu então.
checked_log=""
check_change_log() {
    # O erro de um registo que não existe também se cala: traria a pasta pessoal.
    fingerprint=$({ cksum <"$change_log"; } 2>/dev/null) || fingerprint=""
    if [ -n "$fingerprint" ] && [ "$fingerprint" = "$checked_log" ]; then return 0; fi
    checked_log=$fingerprint
    log_state=clear
    midway_count=0
    midway_lines=""
    previous_state=""
    if app_folder_unreadable; then
        log_state=unreadable
        return 0
    fi
    exists "$change_log" || return 0
    if ! strict_json || [ "$(log_type entries)" != array ]; then
        log_state=unreadable
        return 0
    fi
    count=$(log_value entries)
    index=0
    while [ "$index" -lt "$count" ]; do
        if ! read_entry "entries.$index"; then
            log_state=unreadable
            return 0
        fi
        index=$((index + 1))
    done
}

# O registo é JSON como a app o lê: o `plutil` lê também uma lista de
# propriedades, comentários e vírgulas a mais, e de uma chave repetida lê a
# última, quando a app lê a primeira. Isto recusa tudo isso antes de o `plutil`
# o ler: o leitor nunca é mais tolerante do que a app. Uma chave repetida no
# mesmo objeto, um carácter fora de uma cadeia que o JSON não tem, um texto a
# seguir ao objeto ou uma vírgula antes de fechar dão o registo por ilegível.
strict_json() {
    LC_ALL=C awk '
        BEGIN { depth = 0; objects = 0; in_string = 0; escaped = 0; started = 0; ended = 0; bad = 0 }
        {
            for (i = 1; i <= length($0); i++) {
                c = substr($0, i, 1)
                if (in_string) {
                    if (escaped) { escaped = 0; text = text c }
                    else if (c == "\\") { escaped = 1; text = text c }
                    else if (c == "\"") { in_string = 0; previous = "string" }
                    else text = text c
                    continue
                }
                if (c == " " || c == "\t" || c == "\r") continue
                if (ended || (!started && c != "{")) { bad = 1; exit }
                started = 1
                if (c == "\"") { in_string = 1; text = ""; continue }
                if (c == ":") {
                    if (previous != "string" || kind[depth] != "object") { bad = 1; exit }
                    key = id[depth] SUBSEP text
                    if (key in seen) { bad = 1; exit }
                    seen[key] = 1
                } else if (c == "{" || c == "[") {
                    depth++
                    kind[depth] = c == "{" ? "object" : "array"
                    id[depth] = ++objects
                } else if (c == "}" || c == "]") {
                    if (previous == "," || kind[depth] != (c == "}" ? "object" : "array")) { bad = 1; exit }
                    depth--
                    if (depth == 0) ended = 1
                } else if (c != "," && c !~ /[-+.0-9a-z]/) {
                    bad = 1; exit
                }
                previous = c
            }
        }
        END { exit (bad || in_string || !ended) ? 1 : 0 }
    ' "$change_log" 2>/dev/null
}

# Um valor opcional que a app não escreveu: em falta, ou vazio (`null`).
absent() {
    case $(log_type "$1") in
    '' | '(any)') return 0 ;;
    *) return 1 ;;
    esac
}

is_number() {
    case $(log_type "$1") in
    integer | float) return 0 ;;
    *) return 1 ;;
    esac
}

# Lê uma ação do registo. Falha quando a app não a conseguiria ler. Sendo uma
# ação a meio, junta o que se diz dela a `midway_lines` e a `previous_state`.
read_entry() {
    entry=$1
    # O `id` é um UUID: 8-4-4-4-12 algarismos hexadecimais.
    id=$(log_value "$entry.id") || return 1
    case $id in
    *[!0-9A-Fa-f-]* | *-*-*-*-*-*) return 1 ;;
    ????????-????-????-????-????????????) ;;
    *) return 1 ;;
    esac
    is_number "$entry.time" || return 1
    # Só um texto: de uma lista ou de um objeto, o `plutil` dava um valor que
    # podia passar por um nome.
    [ "$(log_type "$entry.pool")" = string ] || return 1
    pool=$(pool_name "$(log_value "$entry.pool")")
    provider=$(provider_name "$(log_value "$entry.provider")")
    action=$(log_value "$entry.action") || return 1
    [ -n "$pool" ] && [ -n "$provider" ] || return 1
    case $action in
    disable | enable | changePriorities | reauthenticate) ;;
    *) return 1 ;;
    esac

    [ "$(log_type "$entry.accounts")" = array ] || return 1
    accounts=$(log_value "$entry.accounts")
    masked=""
    fields=""
    account=0
    while [ "$account" -lt "$accounts" ]; do
        path="$entry.accounts.$account"
        account=$((account + 1))
        [ "$(log_type "$path.maskedAddress")" = string ] || return 1
        [ "$(log_type "$path.identityHash")" = string ] || return 1
        changes=""
        for side in before after; do
            [ "$(log_type "$path.$side")" = dictionary ] || return 1
            absent "$path.$side.disabled" || [ "$(log_type "$path.$side.disabled")" = bool ] || return 1
            absent "$path.$side.priority" || [ "$(log_type "$path.$side.priority")" = integer ] || return 1
        done
        address=$(log_value "$path.maskedAddress")
        masked="$masked${masked:+, }$address"
        # Os campos que a ação muda: os que ela pede.
        for field in disabled priority; do
            ! absent "$path.after.$field" || continue
            requested=$(log_value "$path.after.$field")
            if absent "$path.before.$field"; then
                before=unknown
            else
                before=$(log_value "$path.before.$field")
            fi
            changes="$changes${changes:+; }$field $before before, $requested requested"
        done
        fields="$fields
    $address: $changes"
    done

    if ! absent "$entry.outcome"; then
        [ "$(log_type "$entry.outcome")" = dictionary ] || return 1
        case $(log_value "$entry.outcome.result") in
        done | notApplied | restored | notRestored | notVerified | identityRefused | timedOut | cancelled | \
            notConfirmed | failed | kept | superseded) ;;
        *) return 1 ;;
        esac
        is_number "$entry.outcome.time" || return 1
        return 0
    fi
    [ "$action" != reauthenticate ] || return 0

    # Uma ação a meio: o que ela fazia, e o estado anterior que o registo tem.
    time=$(action_time "$(log_value "$entry.time")")
    # Uma ação sem contas, que a app lê sem erro, não nomeia uma conta vazia.
    case $action in
    disable) doing="disabling $provider${masked:+ · $masked} in $pool" named=disable ;;
    enable) doing="enabling $provider${masked:+ · $masked} in $pool" named=enable ;;
    changePriorities) doing="changing $provider priorities in $pool${masked:+: $masked}" named="change priorities" ;;
    esac
    log_state=midway
    midway_count=$((midway_count + 1))
    midway_lines="$midway_lines
  $time · $doing"
    previous_state="$previous_state
  $time · $pool · $provider · $named$fields"
    return 0
}

# A desinstalação para sem retirar nada: diz porquê e como desinstalar mesmo assim.
refuse_uninstall() {
    if [ "$log_state" = unreadable ]; then
        echo "install.sh: not uninstalled: the change log cannot be read ($(shown "$change_log"))" >&2
        echo "It may hide an action left midway." >&2
    else
        echo "install.sh: not uninstalled: the change log has an action left midway$midway_lines" >&2
        echo "$1" >&2
    fi
    echo "Nothing was removed. To uninstall anyway: scripts/install.sh uninstall --anyway" >&2
    exit 1
}

removed=""
kept=""
not_removed=""
note_removed() { removed="$removed
  $1"; }
note_kept() { kept="$kept
  $1"; }
note_not_removed() { not_removed="$not_removed
  $1"; }

# Um caminho existe, mesmo que seja uma ligação para nada.
exists() {
    [ -e "$1" ] || [ -L "$1" ]
}

# Retira um caminho, se existir. Falha, e anota-o, quando não o conseguiu retirar.
remove_quietly() {
    exists "$1" || return 0
    rm -rf "$1" 2>/dev/null || true
    if exists "$1"; then
        note_not_removed "$(shown "$1"): could not remove it"
        return 1
    fi
}

# Retira um caminho, se existir, e anota-o com o nome dado.
remove_path() {
    exists "$1" || return 0
    if remove_quietly "$1"; then note_removed "${2:-$(shown "$1")}"; fi
}

# A pasta da app existe e não se consegue ler: não se sabe o que lá está.
app_folder_unreadable() {
    [ -d "$app_folder" ] && { [ ! -r "$app_folder" ] || [ ! -x "$app_folder" ]; }
}

# A pasta da app tem alguma coisa que a app ou o script das chaves escreveram.
# Uma pasta que não se consegue ler conta como tendo.
app_folder_has_app_files() {
    [ -d "$app_folder" ] && [ ! -L "$app_folder" ] || return 1
    app_folder_unreadable && return 0
    for name in $APP_FILES; do
        if exists "$app_folder/$name"; then return 0; fi
    done
    for file in "$app_folder"/.settings.json.*; do
        if exists "$file"; then return 0; fi
    done
    return 1
}

# A pasta da app tem alguma coisa que nem a app nem o script das chaves escreveram.
app_folder_has_foreign_files() {
    for file in "$app_folder"/* "$app_folder"/.[!.]* "$app_folder"/..?*; do
        exists "$file" || continue
        name=${file##*/}
        case " $APP_FILES " in
        *" $name "*) continue ;;
        esac
        case $name in
        .settings.json.*) continue ;;
        esac
        return 0
    done
    return 1
}

# Do que a app guardou, fica alguma coisa neste Mac. Sem nada, os avisos também
# já saíram, ou nunca houve.
app_left_something() {
    app_folder_has_app_files && return 0
    while IFS= read -r path; do
        if exists "$path"; then return 0; fi
    done <<PATHS
$installed_app
$launch_agent
$preferences
$(system_paths)
PATHS
    return 1
}

# Retira os avisos da app do Notification Center. Só a própria app o pode
# fazer: corre-a no modo que retira os avisos e sai (facto 24). Sem a app, ou
# se ela não o confirmar, os avisos que lá estiverem fecham-se à mão; sem nada
# da app no Mac, não há avisos de que falar.
withdraw_notifications() {
    notifications="the notifications of $APP_NAME in Notification Center"
    executable="$installed_app/Contents/MacOS/$EXECUTABLE"
    if [ -x "$executable" ] && "$executable" --withdraw-notifications >/dev/null 2>&1; then
        note_removed "$notifications"
    elif [ -x "$executable" ] || app_left_something; then
        note_not_removed "$notifications: close them by hand"
    fi
}

remove_keychain_item() {
    status=0
    security delete-generic-password -s "$BUNDLE_ID" -a "$KEYCHAIN_ACCOUNT" >/dev/null 2>&1 || status=$?
    case $status in
    0) note_removed "the management keys in the Keychain ($BUNDLE_ID)" ;;
    # 44: o item já não existe.
    44) ;;
    *) note_not_removed "the management keys in the Keychain ($BUNDLE_ID): security delete-generic-password ended with status $status" ;;
    esac
}

# A pasta da app: os ficheiros que a app e o script das chaves escrevem. A pasta
# sai quando fica vazia; com alguma coisa que a app não escreveu, fica. Uma
# pasta da app que seja uma ligação aponta para outra que não é da app: nada se
# apaga lá dentro.
remove_app_folder() {
    if [ -L "$app_folder" ]; then
        note_kept "$(shown "$app_folder"): it is a link to another folder, which stays as it is"
        return 0
    fi
    [ -d "$app_folder" ] || return 0
    if app_folder_unreadable; then
        note_not_removed "$(shown "$app_folder"): could not read it; the files of $APP_NAME may still be there"
        return 0
    fi
    gone=""
    for name in $APP_FILES; do
        exists "$app_folder/$name" || continue
        remove_quietly "$app_folder/$name" || continue
        case $name in
        settings.json) gone="$gone${gone:+, }settings" ;;
        change-log.json) gone="$gone${gone:+, }change log" ;;
        notification-memory.json) gone="$gone${gone:+, }notification memory" ;;
        esac
    done
    # O ficheiro provisório que o script das chaves escreve ao lado das definições.
    for file in "$app_folder"/.settings.json.*; do
        remove_quietly "$file" || true
    done
    if [ -n "$gone" ]; then
        # «settings, change log and notification memory»: o último junta-se com «and».
        case $gone in
        *,*) gone="$(printf '%s' "$gone" | sed 's/\(.*\), /\1 and /')" ;;
        esac
        note_removed "$(shown "$app_folder"): $gone"
    fi
    # Com só ficheiros da app, cada um já está em «Could not remove».
    if rmdir "$app_folder" 2>/dev/null; then
        [ -n "$gone" ] || note_removed "$(shown "$app_folder")"
    elif app_folder_has_foreign_files; then
        note_kept "$(shown "$app_folder"): it holds files $APP_NAME did not write"
    elif ! app_folder_has_app_files; then
        # Vazia, e mesmo assim ficou: a pasta de cima não deixa retirá-la.
        note_not_removed "$(shown "$app_folder"): could not remove it"
    fi
}

# As preferências. O `cfprefsd` guarda-as em memória: apagam-se por ele, que
# costuma apagar também o ficheiro, e depois o ficheiro, se tiver ficado. Contam
# como retiradas quando o ficheiro existia.
remove_preferences() {
    had_preferences=no
    if exists "$preferences"; then had_preferences=yes; fi
    defaults delete "$BUNDLE_ID" >/dev/null 2>&1 || true
    if remove_quietly "$preferences" && [ "$had_preferences" = yes ]; then
        note_removed "$(shown "$preferences")"
    fi
}

# O CLI de gestão é outro programa: fica, e a mensagem di-lo numa linha.
management_cli_installed() {
    for path in "$HOME/.local/bin/cpa-status" "$HOME/.local/bin/cpa-inventory" "$HOME/.local/bin/cpa-reauth" \
        "$HOME/.config/cpa-management"; do
        if exists "$path"; then return 0; fi
    done
    return 1
}

uninstall() {
    anyway=no
    case "${1:-}" in
    '') ;;
    --anyway) anyway=yes ;;
    *) usage ;;
    esac

    # O registo de alterações, antes de tudo e antes de fechar a app.
    if exists "$change_log"; then echo "== Change log $(shown "$change_log")"; fi
    check_change_log
    if [ "$anyway" = no ] && [ "$log_state" != clear ]; then
        if pgrep -f "$installed_process" >/dev/null 2>&1; then
            refuse_uninstall "$APP_NAME is open: let the action end, or review it there with Keep As Is or Restore Previous State, then uninstall again."
        fi
        refuse_uninstall "Open $APP_NAME to review it, with Keep As Is or Restore Previous State, then uninstall again."
    fi

    stop_installed_app

    # A app já não escreve: o registo confere-se outra vez, porque uma ação pode
    # ter começado enquanto ela fechava. Com o pedido explícito, é este o estado
    # anterior que se mostra, uma vez.
    check_change_log
    if [ "$anyway" = no ] && [ "$log_state" != clear ]; then
        refuse_uninstall "$APP_NAME was closed. Open $APP_NAME to review it, with Keep As Is or Restore Previous State, then uninstall again."
    fi
    if [ "$log_state" = midway ]; then
        if [ "$midway_count" -eq 1 ]; then
            echo "install.sh: uninstalling anyway. The change log has this action left midway, with the previous state:$previous_state" >&2
        else
            echo "install.sh: uninstalling anyway. The change log has these actions left midway, with the previous state:$previous_state" >&2
        fi
    elif [ "$log_state" = unreadable ]; then
        echo "install.sh: uninstalling anyway. The change log cannot be read: nothing to show." >&2
    fi

    # Os avisos, com a app ainda no sítio: só ela os retira.
    withdraw_notifications
    remove_path "$launch_agent"
    remove_path "$installed_app" "$(shown "$installed_app"), with Open Report"
    remove_keychain_item
    remove_app_folder
    remove_preferences
    while IFS= read -r path; do remove_path "$path"; done <<PATHS
$(system_paths)
PATHS

    say_what_happened
}

# A mensagem final: o que retirou, o que deixou e porquê. Sem chaves, sem
# endereços completos e sem a pasta pessoal por extenso.
say_what_happened() {
    echo "== Uninstalled $APP_NAME"
    if [ -n "$removed" ]; then
        echo "Removed:$removed"
    elif [ -n "$not_removed" ]; then
        echo "Removed: nothing"
    else
        echo "Removed: nothing; $APP_NAME was not found on this Mac"
    fi
    if management_cli_installed; then
        note_kept "the management CLI, in ~/.local/bin and ~/.config/cpa-management: a separate program, still working"
    fi
    [ -z "$kept" ] || echo "Kept:$kept"
    [ -z "$not_removed" ] || echo "Could not remove:$not_removed"
    echo "System Settings may still list $APP_NAME. macOS keeps that list, and the entry has no effect without the app. A reinstall may ask for the permission again or find it as it was."
    [ -z "$not_removed" ] || exit 1
}

# Os caminhos da app partem da pasta pessoal: sem uma verdadeira (vazia,
# relativa, `/` ou uma pasta que não existe) apontavam para outro sítio, como
# `/Applications`. A instalação e a desinstalação recusam antes de mexer no que for.
require_home() {
    resolved=""
    case ${HOME:-} in
    /*) resolved=$(cd "$HOME" 2>/dev/null && pwd -P) || resolved="" ;;
    esac
    if [ -z "$resolved" ] || [ "$resolved" = / ]; then
        echo "install.sh: HOME must be the absolute path of an existing folder" >&2
        exit 1
    fi
}

usage() {
    echo "usage: install.sh [assemble|install|uninstall [--anyway]]" >&2
    exit 64
}

case "${1:-install}" in
assemble) assemble ;;
install)
    require_home
    install
    ;;
uninstall)
    [ $# -le 2 ] || usage
    require_home
    uninstall "${2:-}"
    ;;
*) usage ;;
esac
