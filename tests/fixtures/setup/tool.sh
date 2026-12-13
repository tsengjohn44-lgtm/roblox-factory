#!/bin/sh
# Symlink only inside a temporary test PATH. Reject any attempt to run an agent.
name=${0##*/}
printf '%s %s\n' "$name" "$*" >> "$HOME/probes"
echo "private diagnostic" >&2
case "$name $*" in
    "gh --version"|"git --version"|"uv --version") exit 0 ;;
    "gh auth status --active --hostname github.com"|"codex login status"|"claude auth status")
        test ! -f "$HOME/signed-out" ;;
    "agy usage") echo "Gemini Models Weekly Limit Remaining 81%" ;;
    "tmux -L factory-check-"*" -f /dev/null new-session -d -s check /usr/bin/true") exit 0 ;;
    *) exit 99 ;;
esac
