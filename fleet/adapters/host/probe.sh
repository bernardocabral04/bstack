# Sonda fixa do adaptador fleet-host. Chega por stdin a `sh -s -- <ação> ...`.
# Os argumentos são validados pelo controlador. Nunca recebe comandos do perfil.
set -u
umask 077
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.t3/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LC_ALL=C
export PATH LC_ALL
state="$HOME/.local/state/fleet"
marker="$state/host-marker"

emit() { printf '%s=%s\n' "$1" "$2"; }
one() { tr -d '\r\n' | head -c "$1"; }

current() {
	cur=$(head -c 256 "$marker" 2>/dev/null | one 256)
	[ -n "$cur" ] || cur=-
	printf '%s' "$cur"
}

probe() {
	port=$1
	shift
	system=$(uname -s 2>/dev/null)
	emit os "$(printf '%s' "$system" | one 32)"
	emit arch "$(uname -m 2>/dev/null | one 32)"
	emit hostname "$(hostname 2>/dev/null | one 255)"
	if [ "$system" = Darwin ]; then
		emit alias "$(scutil --get LocalHostName 2>/dev/null | one 255)"
		emit machine "$(ioreg -rd1 -c IOPlatformExpertDevice 2>/dev/null |
			sed -n 's/.*"IOPlatformUUID" = "\([^"]*\)".*/\1/p' | one 64)"
		emit boot "$(sysctl -n kern.bootsessionuuid 2>/dev/null | one 64)"
		emit xcode "$(xcode-select -p 2>/dev/null | one 255)"
	else
		emit machine "$({ cat /etc/machine-id || cat /var/lib/dbus/machine-id; } 2>/dev/null | one 64)"
		emit boot "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null | one 64)"
	fi
	emit environment "$(head -c 128 "$HOME/.t3/userdata/environment-id" 2>/dev/null | one 128)"
	runtime="$HOME/.t3/userdata/server-runtime.json"
	emit runtime "$(head -c 4096 "$runtime" 2>/dev/null | one 4096)"
	pid=$(sed -n 's/.*"pid"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$runtime" 2>/dev/null | head -n 1)
	if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then emit alive yes; else emit alive no; fi
	emit marker "$(current)"
	for p in "$HOME/.t3/bin/t3" "$HOME/.local/bin/t3"; do
		if [ -x "$p" ]; then
			emit t3cli yes
			break
		fi
	done
	if [ -d "$HOME/.agents/.git" ] && [ ! -L "$HOME/.agents" ]; then
		emit agents "$(git -C "$HOME/.agents" rev-parse --verify HEAD 2>/dev/null | one 64)"
	fi
	if [ "$port" != 0 ]; then
		url="http://127.0.0.1:$port/"
		if command -v curl >/dev/null 2>&1; then
			code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$url" 2>/dev/null)
		elif [ "$system" != Darwin ] && command -v python3 >/dev/null 2>&1; then
			code=$(python3 -I -c 'import sys, urllib.request
try:
    print(urllib.request.urlopen(sys.argv[1], timeout=3).status)
except Exception as e:
    print(getattr(e, "code", 0))' "$url" 2>/dev/null)
		else
			code=unknown
		fi
		emit http "$(printf '%s' "$code" | one 8)"
	fi
	for b in "$@"; do
		if command -v "$b" >/dev/null 2>&1; then emit "bin.$b" yes; else emit "bin.$b" no; fi
	done
}

# Troca o marcador só se o conteúdo atual for o esperado. `-` significa ausente.
mark() {
	if [ -L "$HOME/.local/state" ] || [ -L "$state" ] || [ -L "$marker" ]; then
		emit result refused
		return
	fi
	if [ "$(current)" != "$1" ]; then
		emit result conflict
		return
	fi
	if [ "$2" = - ]; then
		rm -f "$marker" && emit result done || emit result failed
		return
	fi
	mkdir -p "$state" && chmod 700 "$state" || {
		emit result failed
		return
	}
	tmp="$marker.$$"
	if printf '%s\n' "$2" >"$tmp" && mv -f "$tmp" "$marker"; then
		emit result done
	else
		rm -f "$tmp"
		emit result failed
	fi
}

# Reinicia apenas o serviço T3 indicado na configuração privada do operador.
service_state() {
    result=unknown
    case $1 in
    systemd)
        props=$(systemctl --user show --property=LoadState,ActiveState "$2" 2>/dev/null) &&
        printf '%s\n' "$props" | grep -qx 'LoadState=loaded' &&
        printf '%s\n' "$props" | grep -Eq '^ActiveState=(inactive|failed)$' && result=stopped
        ;;
    launchd)
        props=$(launchctl print "gui/$(id -u)/$2" 2>/dev/null) &&
        printf '%s\n' "$props" | grep -Eq '^[[:space:]]*state = (not running|exited)$' && result=stopped
        ;;
    esac
    emit service "$result"
}

restart() {
	case $1 in
	systemd) systemctl --user restart "$2" >/dev/null 2>&1 ;;
	launchd) launchctl kickstart -k "gui/$(id -u)/$2" >/dev/null 2>&1 ;;
	*) false ;;
	esac
	if [ $? -eq 0 ]; then emit result done; else emit result failed; fi
}

emit fleet-host 1
action=${1:-}
[ $# -gt 0 ] && shift
case $action in
probe) probe "$@" ;;
mark) mark "$1" "$2" ;;
service) service_state "$1" "$2" ;;
restart) restart "$1" "$2" ;;
*) emit result invalid ;;
esac
emit end 1
