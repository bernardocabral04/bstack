# Expose the pinned CLI in an existing user-writable PATH on Codex.
if ! command -v fleet >/dev/null; then
    # Keep npm logs and Node's compile cache in the disposable build directory.
    prefix=$(env -i HOME="$stage" TMPDIR="$stage" PATH="$PATH" npm prefix -g 2>/dev/null || true)
    for bin in "$HOME/.local/bin" "$prefix/bin" /usr/local/bin; do
        case ":$PATH:" in *":$bin:"*) ;; *) continue ;; esac
        if [ "$bin" = "$HOME/.local/bin" ]; then mkdir -p "$bin"; fi
        if [ -d "$bin" ] && [ -w "$bin" ] && [ "$bin" != /bin ]; then
            ln -s "$dest" "$bin/fleet"
            break
        fi
    done
fi
if command -v fleet >/dev/null; then verify "$(command -v fleet)"; fi
