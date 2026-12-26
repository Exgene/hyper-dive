#!/bin/bash
# Started by desktop.sh, on the private bus.
trap 'kill $(jobs -p) 2>/dev/null; sleep .5; kill -9 $(jobs -p) 2>/dev/null' EXIT
[ "${SOUND:-}" = room ] && SCREEN=${SCREEN:-640x360}; SCREEN=${SCREEN:-1916x1038}
mutter --headless --wayland --no-x11 --wayland-display=iso-mutter --virtual-monitor $SCREEN >$ISO/mutter.log 2>&1 &
for i in {1..50}; do [ -S $XDG_RUNTIME_DIR/iso-mutter ] && break; sleep .1; done
export WAYLAND_DISPLAY=iso-mutter
# vfr: in here Hyprland now and then does not draw what a window shows last, until the pointer moves, so eyes would see an old page.
cat > $XDG_CONFIG_HOME/hypr/hyprland.lua <<'L'
hl.config({ debug = { vfr = false }, binds = { workspace_back_and_forth = true, allow_workspace_cycles = true }, xwayland = { enabled = false }, misc = { disable_hyprland_logo = true }, animations = { enabled = false } })
L
Hyprland --config $XDG_CONFIG_HOME/hypr/hyprland.lua >$ISO/hypr.log 2>&1 &
for i in {1..80}; do H=$(ls $XDG_RUNTIME_DIR/hypr 2>/dev/null | head -1); [ -n "$H" ] && [ -S $XDG_RUNTIME_DIR/hypr/$H/.socket.sock ] && W=$(ls $XDG_RUNTIME_DIR | grep -E '^wayland-[0-9]+$' | head -1) && [ -n "$W" ] && break; sleep .1; done
export HYPRLAND_INSTANCE_SIGNATURE=$H WAYLAND_DISPLAY=$W
ATSPI_DBUS_IMPLEMENTATION=dbus-daemon /usr/libexec/at-spi-bus-launcher --launch-immediately 2>$ISO/a11y.log &
sleep .3; /usr/libexec/at-spi2-registryd 2>>$ISO/a11y.log &
sleep .5
[ -n "${TEXT_SIZE:-}" ] && gsettings set org.gnome.desktop.interface text-scaling-factor $TEXT_SIZE

if [ -n "${SOUND:-}" ]; then
  P=$XDG_CONFIG_HOME; mkdir -p $P/pipewire/pipewire.conf.d $P/wireplumber/wireplumber.conf.d
  sink() { echo "{ factory = adapter args = { factory.name = support.null-audio-sink node.name = $1 media.class = $2 audio.position = [ $3 ] priority.session = $4 monitor.channel-volumes = true object.linger = true } }"; }
  { echo "context.objects = ["; sink lab-speakers Audio/Sink "FL FR" 2000
    [ $SOUND = room ] && { sink lab-user Audio/Sink "FL FR" 10; sink lab-room Audio/Source/Virtual MONO 2000; }; echo "]"; } > $P/pipewire/pipewire.conf.d/lab.conf
  echo 'wireplumber.profiles = { main = { hardware.audio = disabled hardware.bluetooth = disabled hardware.video-capture = disabled } }' > $P/wireplumber/wireplumber.conf.d/none.conf
  export PULSE_SERVER=unix:$XDG_RUNTIME_DIR/pulse/native
  pipewire >$ISO/pw.log 2>&1 & sleep .4; wireplumber >$ISO/wp.log 2>&1 &
  if [ $SOUND = room ]; then  # what the speakers play reaches the microphone 60 ms later, quieter
    sleep 1; pw-loopback --delay 0.06 -C lab-speakers --capture-props='{stream.capture.sink=true}' --playback-props="{node.name=lab-echo node.autoconnect=false}" >$ISO/loop.log 2>&1 &
    sleep 1.5
    for c in FL FR; do pw-link lab-echo:output_$c lab-room:input_MONO; pw-link lab-user:monitor_$c lab-room:input_MONO; done
    wpctl set-volume $(pw-cli info lab-echo | sed -n 's/.*id: \([0-9]*\).*/\1/p' | head -1) ${ECHO:-0.5}
  else
    pipewire-pulse >$ISO/pp.log 2>&1 &
    for i in {1..40}; do [ -S $XDG_RUNTIME_DIR/pulse/native ] && break; sleep .1; done
  fi
fi

if [ -n "${APP:-}" ]; then
  A="$HOME/app"
  for d in "$A" "$XDG_CONFIG_HOME"; do  # a new profile that does not ask about updates: that dialog blocks the app
    mkdir -p "$d/YouTube Music"
    echo '{"url":"https://music.youtube.com","options":{"appVisible":true,"autoUpdates":false,"resumeOnStart":true,"startingPage":""},"__internal__":{"migrations":{"version":"3.11.0"}}}' > "$d/YouTube Music/config.json"
  done
  mkdir -p "$XDG_DATA_HOME/applications"
  sed 's#^Exec="/opt/YouTube Music/youtube-music"#& --ozone-platform=wayland#' /usr/share/applications/youtube-music.desktop >"$XDG_DATA_HOME/applications/youtube-music.desktop"
  env -u SARVAM_API_KEY XDG_CONFIG_HOME="$A" ACCESSIBILITY_ENABLED=${ACC-1} "/opt/YouTube Music/youtube-music" --ozone-platform=wayland ${FLAGS---force-renderer-accessibility} >$ISO/app.log 2>&1 &
fi
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$REPO:$REPO/tests/lab:$REPO/tests/live:$REPO/evals/cases "$HERE_PYTHON" -u "$@"
