# zsh reads this first in kmux sessions of Kilix (config/tmux.conf points ZDOTDIR here). It gives
# ZDOTDIR back, reads your own .zshenv, and lets zsh say where each command starts and ends (OSC 133).
if [[ -n ${KILIX_ZDOTDIR-} ]]; then export ZDOTDIR=$KILIX_ZDOTDIR; else unset ZDOTDIR; fi
unset KILIX_ZDOTDIR
[[ ! -r ${ZDOTDIR-$HOME}/.zshenv ]] || source ${ZDOTDIR-$HOME}/.zshenv

if [[ -o interactive ]]; then
    _kilix_marks_end() {
        local ended=$?
        # zsh marks output without a newline before it calls this, which would then belong to
        # the output. So it is done here instead, after the end.
        [[ -o promptsp && -o promptcr ]] && { unsetopt promptsp; typeset -g _kilix_marks_eol=1 }
        [[ -z ${_kilix_marks_started-} ]] || print -n "\e]133;D;$ended\a"
        if [[ -n ${_kilix_marks_eol-} ]]; then
            local mark=${(%)${PROMPT_EOL_MARK-%B%S%#%s%b}} plain=${(%)${${PROMPT_EOL_MARK-%#}//\%[BbSsUuEe]/}}
            print -n -- "$mark${(l:COLUMNS-${#plain}:)}\r${(l:${#plain}:)}\r"
        fi
        print -n '\e]133;A\a'
        unset _kilix_marks_started
        return $ended
    }
    _kilix_marks_start() { typeset -g _kilix_marks_started=1; print -n '\e]133;C\a' }
    _kilix_marks_started=1  # the first prompt says that this shell gives marks
    typeset -ga precmd_functions preexec_functions
    precmd_functions=(_kilix_marks_end $precmd_functions)
    preexec_functions+=(_kilix_marks_start)
fi
