#!/bin/bash
# Started by lab.sh. A private runtime and home folder, and in there a bus, a compositor without a screen, and Hyprland.
export ISO=$(mktemp -d /tmp/hd.XXXX); chmod 700 "$ISO"
export XDG_RUNTIME_DIR=$ISO/r HOME=$ISO/h XDG_CONFIG_HOME=$ISO/h/.config XDG_DATA_HOME=$ISO/h/.local/share XDG_CACHE_HOME=$ISO/h/.cache
mkdir -m700 -p "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME/hypr" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" "$ISO/svc"
unset DISPLAY WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE HYPRLAND_CMD DBUS_SESSION_BUS_ADDRESS AT_SPI_BUS_ADDRESS XDG_SESSION_ID
[ -f /usr/share/dbus-1/services/ca.desrt.dconf.service ] && cp /usr/share/dbus-1/services/ca.desrt.dconf.service "$ISO/svc/"
cat > "$ISO/bus.conf" <<B
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><servicedir>$ISO/svc</servicedir><listen>unix:tmpdir=/tmp</listen><policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy></busconfig>
B
timeout -k 5 "$T" dbus-run-session --config-file="$ISO/bus.conf" -- bash "$LABDIR/inner.sh" "$@"
code=$?; [ -n "${KEEP:-}" ] || rm -rf "$ISO"; exit $code
