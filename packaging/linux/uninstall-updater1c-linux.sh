#!/bin/bash
set -eu
if [[ $(/usr/bin/dpkg-query -W -f='${Status}' updater1c-linux 2>/dev/null) == 'install ok installed' ]]; then
    echo 'Для удаления пакета выполните sudo apt remove updater1c-linux'
    exit 1
fi
file="$(dirname "$0")/../../dist/updater1c-linux-$(cat /opt/updater1c-linux/VERSION).run"
[[ -f "$file" ]] || { echo 'Запустите установщик вашей версии с параметром --remove'; exit 1; }
exec /bin/bash "$file" --remove
