#!/bin/sh
set -eu
cd "$(dirname "$0")"
bin="$HOME/.local/bin"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
config="${XDG_CONFIG_HOME:-$HOME/.config}"
mkdir -p "$bin" "$apps" "$config/autostart" "$config/ak820-control"
install -m 755 dist/Ak820Control "$bin/Ak820Control.new"
mv -f "$bin/Ak820Control.new" "$bin/Ak820Control"
cat > "$apps/ak820-control.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=AK820 Control
Comment=AJAZZ AK820 Pro
Icon=input-keyboard
Exec="$bin/Ak820Control"
Terminal=false
Categories=Settings;HardwareSettings;
EOF
sed '/^Exec=/s/$/ --tray/' "$apps/ak820-control.desktop" > "$config/autostart/ak820-control.desktop"
if [ ! -e "$config/ak820-control/music-installed" ]; then
    echo 'При первом USB-подключении программа отключит сон экрана и таймер выхода из плеера.'
    touch "$config/ak820-control/setup-music" "$config/ak820-control/music-installed"
fi

# A reload alone leaves already connected dongles without a seat ACL.
rules=70-ak820-control.rules
if [ "${1:-}" != "--user-only" ]; then
    if ! cmp -s "$rules" "/etc/udev/rules.d/$rules"; then
        sudo install -m 644 "$rules" "/etc/udev/rules.d/$rules"
    fi
    for node in /sys/class/hidraw/hidraw*; do
        [ -r "$node/device/uevent" ] || continue
        grep -Eq '^HID_ID=0003:00000C45:0000(8009|FDFD)$' "$node/device/uevent" || continue
        [ "$(od -An -tx1 -N5 "$node/device/report_descriptor" | tr -d ' \n')" = 0660ff0961 ] || continue
        dev="/dev/${node##*/}"
        if [ ! -r "$dev" ] || [ ! -w "$dev" ]; then
            echo "Обновляю права $dev"
            sudo udevadm control --reload-rules
            sudo udevadm trigger --settle --action=change "$node"
        fi
    done
fi
"$bin/Ak820Control" --check || echo 'Проверьте подключение и права udev по README.md'
if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    mkdir -p "${XDG_STATE_HOME:-$HOME/.local/state}/ak820-control"
    nohup "$bin/Ak820Control" --tray >"${XDG_STATE_HOME:-$HOME/.local/state}/ak820-control/start.log" 2>&1 </dev/null &
fi
echo 'Установлено. Автозапуск в фоне при входе включён.'
