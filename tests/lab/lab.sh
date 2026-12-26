#!/bin/bash
# lab.sh SCRIPT.py [args]: run a script on a private desktop: its own Hyprland, session bus, accessibility bus and
# home folder, on no screen. Nothing in it can reach your windows, your profile or your input.
#   T=100     seconds before it is ended          LIVE=1   with the keys for the AI models
#   APP=1     start a signed-out YouTube Music    SOUND=null|room   a sound server of its own; `room` has an echo
#   SCALE=1.333333  scale of the monitor        TEXT_SIZE=1.25  text size in the system settings
#   REPO=...  test another checkout
set -u
export LABDIR=$(cd "$(dirname "$0")" && pwd)
HERE=$(cd "$LABDIR/../.." && pwd)
export REPO=${REPO:-$HERE} T=${T:-100} HYPERDIVE_SPEAK=${HYPERDIVE_SPEAK-0} HYPERDIVE_LANGUAGE=${HYPERDIVE_LANGUAGE-en-IN}
PROJECT=${PROJECT:-$HERE}  # where the keys and the Python packages are
export HERE_PYTHON=$PROJECT/.venv/bin/python
export LAB=${LAB:-${XDG_CACHE_HOME:-$HOME/.cache}/hyper-dive/lab}  # logs, pictures and locks
export HELIUM=${HELIUM:-$HOME/Apps/helium.AppImage}  # inside, HOME is another one
mkdir -p "$LAB"/{hb,browser,hunta/results}
for need in mutter Hyprland dbus-run-session uv grim playerctl; do command -v $need >/dev/null || { echo "the lab needs $need"; exit 3; }; done
C=(bash "$LABDIR/desktop.sh" "$@")
if [ -n "${SOUND:-}" ]; then  # without the real devices, so that it can never be heard or listen
  unset PULSE_SERVER PULSE_RUNTIME_PATH PIPEWIRE_REMOTE PIPEWIRE_RUNTIME_DIR
  C=(bwrap --dev-bind / / --proc /proc --tmpfs /run/user --tmpfs /dev/snd --tmpfs /tmp/.X11-unix --unshare-pid --die-with-parent "${C[@]}")
fi
[ -z "${LIVE:-}" ] && exec "${C[@]}"
cd "$PROJECT" && exec uv run -q --no-sync --env-file local.env --env-file api-key.file "${C[@]}"
