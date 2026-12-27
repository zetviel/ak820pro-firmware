#!/usr/bin/env bash
# Build in an isolated tree. This script never communicates with a keyboard.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
rev=75d2d9b19cc6ca29762a02e975c10118e8c7bdde
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
git init -q
git remote add origin https://github.com/fpb/qmk_firmware.git
git fetch --depth=1 origin "$rev"
git checkout --detach FETCH_HEAD
if [[ -n "${VIRTUAL_ENV:-}" ]]; then python3 -m pip install -r requirements.txt; fi
git submodule update --init --depth 1 --jobs 4 lib/chibios lib/chibios-contrib lib/printf lib/lufa lib/vusb
board=keyboards/a_jazz/ak820pro
for patch in hardware_pwm i2c_fallback rtc_lld spi_fifo_pump; do
    git -C lib/chibios-contrib apply --whitespace=nowarn "$work/$board/$patch.diff"
done
cp -R "$root/firmware/ak820pro/." "$board/"
export QMK_HOME="$work"
qmk compile -kb a_jazz/ak820pro -km default -e LCD_PANEL=v1 -j "${JOBS:-2}"
image=a_jazz_ak820pro_default.bin
test -s "$image"
arm-none-eabi-size .build/a_jazz_ak820pro_default.elf
mkdir -p "$root/dist"
install -m 644 "$image" "$root/dist/ak820pro-lcd-v1.bin"
sha256sum "$root/dist/ak820pro-lcd-v1.bin"