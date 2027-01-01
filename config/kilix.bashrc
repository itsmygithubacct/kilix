# shellcheck shell=bash
# kilix shell rc — loaded via `bash --rcfile` when kilix starts a shell (see
# the `-o shell=` in ../kilix). This is how kilix carries prompt/shell tweaks
# WITHOUT putting them in ~/.bashrc, where they would also leak into regular
# shells and tmux. Order: your normal bashrc, then kitty's shell integration
# (kept working because a custom rcfile disables kitty's auto-injection), then
# the kilix-only prompt.

# 0. the user's private bin, exactly as Debian's ~/.profile adds it. Kilix
#    panes are non-login shells, so ~/.profile never runs for them and every
#    stack tool installed into ~/.local/bin (kilix-rollout-resume, kilix-tts,
#    bonsai-cpu, ...) would be "command not found" in the very terminal that
#    installed it. Guarded so a PATH that already carries it is left alone —
#    this file is also sourced by nested shells.
if [ -d "$HOME/.local/bin" ]; then
    case ":$PATH:" in
        *":$HOME/.local/bin:"*) ;;
        *) PATH="$HOME/.local/bin:$PATH" ;;
    esac
    export PATH
fi

# 1. your normal interactive shell setup
[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"

# 2. kitty shell integration — cwd reporting (so new tabs/splits inherit the
#    current directory) and prompt marks. Manual, since a custom --rcfile turns
#    off kitty's automatic injection. kitty sets KITTY_INSTALLATION_DIR.
if [ -n "${KITTY_INSTALLATION_DIR:-}" ] && \
   [ -r "$KITTY_INSTALLATION_DIR/shell-integration/bash/kitty.bash" ]; then
    export KITTY_SHELL_INTEGRATION="${KITTY_SHELL_INTEGRATION:-enabled}"
    . "$KITTY_INSTALLATION_DIR/shell-integration/bash/kitty.bash"
fi

# 3. kilix-only prompt. Drop your prompt customisation in
#    ~/.local/gpu_terminal/sources/kilix/config/prompt.bash (kilix-local, not committed) to have it apply
#    to kilix sessions only. If that file is absent, kilix falls back to a
#    synth-shell prompt when you have one installed.
if [[ $- == *i* ]]; then
    _kilix_source_root="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}"
    if [ -f "${KILIX_HOME:-$_kilix_source_root/kilix}/config/prompt.bash" ]; then
        . "${KILIX_HOME:-$_kilix_source_root/kilix}/config/prompt.bash"
    elif [ -f "$HOME/.config/synth-shell/synth-shell-prompt.sh" ]; then
        . "$HOME/.config/synth-shell/synth-shell-prompt.sh"
    fi
fi

# 4. Pleb sessions (Plebian-OS): the whole desktop is this Kilix. A native X11
#    window escapes its page/pane controls even when the session's fallback
#    Openbox can raise it. Alias the
#    GUI apps to `kilix run <app>`, which gives each one a private X server
#    streamed into a tab. Detection: the XDG session markers exported by
#    pleb-session. Force on/off with KILIX_RUN_ALIASES=1/0; add or remove apps
#    with KILIX_RUN_ALIAS_APPS="foo bar" and
#    KILIX_RUN_ALIAS_EXCLUDE_APPS="baz". Only real PATH commands are wrapped
#    (an alias or function you defined in ~/.bashrc wins), and rcfiles are read
#    by interactive shells only — scripts exec'ing binaries are unaffected.
case "${KILIX_RUN_ALIASES:-}" in
    1|yes|true|on)  _kilix_run_aliases=1 ;;
    0|no|false|off) _kilix_run_aliases=0 ;;
    *) if [ "${XDG_SESSION_DESKTOP:-}" = pleb ] || [ "${XDG_CURRENT_DESKTOP:-}" = Pleb ]; then
           _kilix_run_aliases=1
       else
           _kilix_run_aliases=0
       fi ;;
esac
if [ "$_kilix_run_aliases" = 1 ]; then
    _kilix_source_root="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}"
    _kilix_bin="$(type -P kilix 2>/dev/null || true)"
    [ -n "$_kilix_bin" ] \
        || _kilix_bin="${KILIX_HOME:-$_kilix_source_root/kilix}/kilix"
    # Start with widely used Debian GUI command names so manually installed
    # binaries without a .desktop file are covered. Then add every visible,
    # non-terminal application in the installed XDG desktop catalogue. The
    # helper deliberately rejects interpreters, generic dispatchers, hidden
    # services and desktop infrastructure so `python3`, `sh`, `openbox`, etc.
    # remain ordinary terminal commands.
    _kilix_apps=(
        abiword atril audacious blender brave-browser chromium chromium-browser
        code codium discord dolphin editres eog epiphany evince feh firefox
        firefox-esr galculator geany gedit gimp gnome-calculator gnome-terminal
        google-chrome google-chrome-stable gnumeric inkscape kate konsole krita
        libreoffice mousepad nautilus obconf okular opera pcmanfm qpdfview
        qemu-system-aarch64 qemu-system-arm qemu-system-i386 qemu-system-x86_64
        rhythmbox signal-desktop slack smplayer soffice spotify steam
        sublime_text system-config-printer telegram-desktop thunar thunderbird
        uxterm vivaldi-stable vlc xev xfd xfontsel xmessage xpdf xterm zenity
        zoom
    )
    _kilix_gui_catalog="${BASH_SOURCE[0]%/*}/gui_apps.py"
    _kilix_python="$(type -P python3 2>/dev/null || true)"
    # A Pleb session already has a launcher on PATH for every catalogue entry.
    if [ -z "${KILIX_GUI_ROUTE_BIN:-}" ] \
            && [ -n "$_kilix_python" ] && [ -r "$_kilix_gui_catalog" ]; then
        while IFS= read -r _kilix_app; do
            [ -n "$_kilix_app" ] && _kilix_apps+=("$_kilix_app")
        done < <("$_kilix_python" "$_kilix_gui_catalog" 2>/dev/null)
    fi
    # These answer the shell that starts them, with an exit status, an event or
    # a list on the terminal; a tab would return at once and drop the answer. So
    # a session with launchers adds no alias for them. Its own launchers, such
    # as those for two QEMU commands, still count.
    _kilix_direct_apps=" "
    [ -z "${KILIX_GUI_ROUTE_BIN:-}" ] \
        || _kilix_direct_apps=" editres feh qemu-system-aarch64 qemu-system-arm qemu-system-i386 qemu-system-x86_64 xev xfd xfontsel xmessage zenity "
    read -r -a _kilix_extra_apps <<< "${KILIX_RUN_ALIAS_APPS:-}"
    _kilix_apps+=("${_kilix_extra_apps[@]}")
    read -r -a _kilix_excluded_apps <<< "${KILIX_RUN_ALIAS_EXCLUDE_APPS:-}"
    declare -A _kilix_seen_apps=()
    for _kilix_app in "${_kilix_apps[@]}"; do
        [ -n "$_kilix_app" ] || continue
        [ -z "${_kilix_seen_apps[$_kilix_app]+x}" ] || continue
        _kilix_seen_apps[$_kilix_app]=1
        _kilix_excluded=0
        for _kilix_excluded_app in "${_kilix_excluded_apps[@]}"; do
            if [ "$_kilix_app" = "$_kilix_excluded_app" ]; then
                _kilix_excluded=1
                break
            fi
        done
        [ "$_kilix_excluded" = 0 ] || continue
        # Terminal media players must stay in the calling pane. Their desktop
        # entries can otherwise reintroduce the GUI wrapper through discovery.
        case "$_kilix_app" in kilix|kitty|kitten|mpv|kilix-mpv|kilix-video) continue ;; esac
        # Cheap tests first: every new shell runs this for each name.
        type -P "$_kilix_app" >/dev/null 2>&1 || continue
        case "$_kilix_direct_apps" in *" $_kilix_app "*)
            case " ${_kilix_extra_apps[*]} " in *" $_kilix_app "*) ;; *) continue ;; esac ;;
        esac
        # The session's own launcher wins; this covers well-known commands it
        # has none for, such as an application installed after login.
        if [ -n "${KILIX_GUI_ROUTE_BIN:-}" ] && [ -x "$KILIX_GUI_ROUTE_BIN/$_kilix_app" ]; then
            continue
        fi
        if [ "$(type -t "$_kilix_app" 2>/dev/null)" = file ]; then
            # The launcher keeps --version, headless and nested uses direct,
            # exactly as the session's own launchers do.
            if [ -n "${KILIX_GUI_ROUTE_BIN:-}" ] && [ -n "$_kilix_python" ]; then
                # shellcheck disable=SC2139  # expand the paths now, by design
                alias "$_kilix_app"="$(printf '%q -B %q launch %q %q' "$_kilix_python" \
                    "${_kilix_gui_catalog%/*}/gui_route.py" "$_kilix_bin" "$(type -P "$_kilix_app")")"
            else
                # shellcheck disable=SC2139  # expand $_kilix_bin now, by design
                alias "$_kilix_app"="$(printf '%q run %q' "$_kilix_bin" "$_kilix_app")"
            fi
        fi
    done
    unset _kilix_app _kilix_apps _kilix_bin _kilix_direct_apps _kilix_excluded \
        _kilix_excluded_app _kilix_excluded_apps _kilix_extra_apps \
        _kilix_gui_catalog _kilix_python _kilix_seen_apps
fi
unset _kilix_run_aliases

# 5. Streamed session (`kilix serve`, KILIX_STREAM=1): inline images must use
#    direct transmission or they won't survive a remote/tmux attach. Force icat
#    to stream + unicode-placeholders so images render on every attached device.
#    (No effect on a normal local kilix shell, where KILIX_STREAM is unset.)
if [ "${KILIX_STREAM:-}" = 1 ]; then
    icat() { command kitten icat --transfer-mode=stream --unicode-placeholder "$@"; }
    kitten() {
        if [ "${1:-}" = icat ]; then
            shift
            command kitten icat --transfer-mode=stream --unicode-placeholder "$@"
        else
            command kitten "$@"
        fi
    }
fi

# 6. tmux-cli's `tb` pane logger. `kilix tmux` installs the pinned
#    tmux-tui/tmux-cli source closure, but publishes tb.py as a `tb` command
#    only when asked (--with-tb). Alias the delivered tb.py in kilix shells so
#    the logger works out of the box, resolved through the installer's own
#    stamp + managed checkout — the exact file a --with-tb link would point at.
#    Never clobbers: an existing `tb` command/alias/function wins — silently
#    when it already IS the delivered tb.py, with a note otherwise.
if [[ $- == *i* ]]; then
    _kilix_tb_storage="${KILIX_STORAGE_HOME:-${GPU_TERMINAL_HOME:-$HOME/.local/gpu_terminal}/kilix}"
    _kilix_tb_stamp="${KILIX_STATE_DIRECTORY:-$_kilix_tb_storage/state}/tmux-tui-install.refs"
    _kilix_tb_ref=""
    if [ -f "$_kilix_tb_stamp" ] && [ -r "$_kilix_tb_stamp" ]; then
        while IFS='=' read -r _kilix_tb_key _kilix_tb_value; do
            [ "$_kilix_tb_key" = tmux-tui ] && _kilix_tb_ref="$_kilix_tb_value"
        done < "$_kilix_tb_stamp"
    fi
    # the installer only ever stamps full commit SHAs — anything else is a
    # corrupt stamp, not a path component
    [[ "$_kilix_tb_ref" =~ ^[0-9a-fA-F]{40}$ ]] || _kilix_tb_ref=""
    _kilix_tb_py="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}/.tmux-tui-sources/tmux-tui-$_kilix_tb_ref/tmux-cli/tb.py"
    if [ -n "$_kilix_tb_ref" ] && [ -x "$_kilix_tb_py" ]; then
        _kilix_tb_kind="$(type -t tb 2>/dev/null || true)"
        if [ -z "$_kilix_tb_kind" ]; then
            # shellcheck disable=SC2139  # expand the resolved path now, by design
            alias tb="$(printf '%q' "$_kilix_tb_py")"
        elif ! { [ "$_kilix_tb_kind" = file ] &&
                 [ "$(readlink -f -- "$(type -P tb)" 2>/dev/null)" = \
                   "$(readlink -f -- "$_kilix_tb_py" 2>/dev/null)" ]; }; then
            # Use the actual definition and delivered logger as the identity.
            # Creating a directory atomically lets only one new shell print.
            _kilix_tb_notices="${_kilix_tb_stamp%/*}/tb-notices"
            if _kilix_tb_notice_id="$(
                # sha256sum (GNU); FreeBSD's base sha256 prints the bare digest.
                { printf '%s\0' "$_kilix_tb_py"; type tb; } |
                    if command -v sha256sum >/dev/null 2>&1; then sha256sum; else /sbin/sha256; fi
            )" && (
                umask 077
                mkdir -p -- "$_kilix_tb_notices" &&
                    mkdir -- "$_kilix_tb_notices/${_kilix_tb_notice_id%% *}"
            ) 2>/dev/null; then
                printf 'kilix: leaving the existing tb %s in place; the tmux-cli logger is %s\n' \
                    "$_kilix_tb_kind" "$_kilix_tb_py" >&2
            fi
        fi
    fi
    unset _kilix_tb_storage _kilix_tb_stamp _kilix_tb_ref _kilix_tb_key \
        _kilix_tb_value _kilix_tb_py _kilix_tb_kind _kilix_tb_notices _kilix_tb_notice_id
fi

# 7. Pane and tab verbs. Thin wrappers over `kilix pane` / `kilix tab`;
#    everything real lives in kilix_sdk.panes, and no front end calls
#    `kitten @` directly. Defined only inside a live Kilix (KITTY_LISTEN_ON is
#    set), so `pane` and `tab` stay free names in an ordinary terminal, over
#    ssh, and in scripts. KILIX_PANE_VERBS=0 opts out, matching the
#    KILIX_RUN_ALIASES convention in section 4.
#
#    Functions, not aliases: an alias cannot take positional arguments, and
#    `pane below -- make test` needs them.
#
#    Do-not-clobber: this requires the name to be unset *entirely*, which is a
#    deliberate divergence from section 4's `type -t ... = file` test, not a
#    misreading of it. Section 4 wraps PATH commands, so a `file` is exactly
#    what it may replace. Here `pane` and `tab` are ordinary words a user may
#    reasonably have bound to their own function or alias, so anything already
#    defined under either name wins and Kilix stays out of the way.
case "${KILIX_PANE_VERBS:-}" in
    0|no|false|off) _kilix_pane_verbs=0 ;;
    *)              _kilix_pane_verbs=1 ;;
esac
if [ -n "${KITTY_LISTEN_ON:-}" ] && [ "$_kilix_pane_verbs" = 1 ]; then
    for _kilix_verb in pane tab; do
        if [ -n "$(type -t "$_kilix_verb" 2>/dev/null)" ]; then
            continue
        fi
        eval "$_kilix_verb() { command kilix $_kilix_verb \"\$@\"; }"
    done
    # Completion lives beside this file so it is found wherever the checkout
    # is, and is sourced from this section rather than installed globally.
    _kilix_rc_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd -P)"
    _kilix_pane_completions="$_kilix_rc_dir/completions/kilix-pane.bash"
    [ -z "$_kilix_rc_dir" ] && _kilix_pane_completions=""
    if [ -n "$_kilix_pane_completions" ] && [ -r "$_kilix_pane_completions" ]; then
        # shellcheck source=/dev/null
        . "$_kilix_pane_completions"
    fi
    unset _kilix_verb _kilix_rc_dir _kilix_pane_completions
fi
unset _kilix_pane_verbs

# A killed TUI or disconnected SSH session cannot run its terminal cleanup.
# Recover input protocols at the local shell prompt, before readline accepts
# another command. Clear keyboard stacks on both screens; they are separate.
# Bash preserves the preceding status for each PROMPT_COMMAND entry.
if [[ $- == *i* ]]; then
    _kilix_prompt_restore_terminal() {
        if [[ -t 1 ]]; then
            builtin printf '\033[?2026l\033[?1000l\033[?1001l\033[?1002l\033[?1003l\033[?1004l\033[?1005l\033[?1006l\033[?1015l\033[?1016l\033[<255u\033[>4;0m\033[?1049l\033[<255u\033[>4;0m\033[?25h\033[0m'
        fi
        return 0
    }
    # Preserve both Bash's array form and a user's complete string command;
    # never split or eval the latter while registering the hook.
    if [[ ${PROMPT_COMMAND[*]-} != *'_kilix_prompt_restore_terminal'* ]]; then
        PROMPT_COMMAND=(_kilix_prompt_restore_terminal "${PROMPT_COMMAND[@]}")
    fi
fi

# 8. Shift+arrow keys. Kilix sends them in the xterm form (Shift+Up is
#    ESC [ 1 ; 2 A), and Debian's /etc/inputrc binds no Shift+arrow. Readline
#    then gives up on the sequence with a beep and inserts its final byte, so
#    Shift+Up typed "A". Bind each one to what the plain arrow does by
#    default. A Shift+arrow already bound in ~/.inputrc or ~/.bashrc (to a
#    function, a macro or a shell command) wins. Readline lists ESC as "\e"
#    or, when it converts meta characters (the C locale), as "\M-".
if [[ $- == *i* ]]; then
    _kilix_bound="$({ builtin bind -p; builtin bind -s; builtin bind -X; } 2>/dev/null)"
    for _kilix_arrow in A:previous-history B:next-history C:forward-char D:backward-char; do
        _kilix_end="[1;2${_kilix_arrow%%:*}\""
        case $'\n'"$_kilix_bound" in
            *$'\n''"\e'"$_kilix_end"*|*$'\n''"\M-'"$_kilix_end"*) ;;
            *) builtin bind "\"\\e$_kilix_end: ${_kilix_arrow#*:}" 2>/dev/null ;;
        esac
    done
    unset _kilix_bound _kilix_arrow _kilix_end
fi
