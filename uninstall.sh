#!/bin/bash
set -euo pipefail
if [[ "$(uname -s)" != Darwin ]]; then echo 'Только для macOS.' >&2; exit 1; fi
if [[ $EUID -ne 0 ]]; then exec sudo /bin/bash "$0" "$@"; fi
APP_BASE='/Library/Application Support/XrayProxyManager'
PLIST='/Library/LaunchDaemons/com.serjeleone.xray-proxy-manager.plist'
SERVICE_USER="$(/usr/libexec/PlistBuddy -c 'Print UserName' "$PLIST" 2>/dev/null || true)"
if [[ -n "$SERVICE_USER" && -x "$APP_BASE/runtime/python/bin/python3.12" ]]; then
  SERVICE_UID="$(id -u "$SERVICE_USER")"
  SERVICE_HOME_DIR="$("$APP_BASE/runtime/python/bin/python3.12" -c 'import pwd,sys; print(pwd.getpwnam(sys.argv[1]).pw_dir)' "$SERVICE_USER")"
  launchctl bootout "gui/$SERVICE_UID/com.serjeleone.xray-proxy-manager.wifi" 2>/dev/null || true
  rm -f "$SERVICE_HOME_DIR/Library/LaunchAgents/com.serjeleone.xray-proxy-manager.wifi.plist"
fi
launchctl bootout system/com.serjeleone.xray-proxy-manager 2>/dev/null || true
rm -f /Library/LaunchDaemons/com.serjeleone.xray-proxy-manager.plist
if [[ "$(readlink /usr/local/bin/xpm || true)" == "$APP_BASE/runtime/bin/xpm" ]]; then rm /usr/local/bin/xpm; fi
rm -rf "$APP_BASE/cache" "$APP_BASE/runtime" "$APP_BASE/runtime.previous"
echo "Сервис удалён. Настройки, подписка и история сохранены в: $APP_BASE/data"
echo 'Системные настройки прокси, если вы меняли их вручную, отключите самостоятельно.'
