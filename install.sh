#!/bin/bash
set -euo pipefail
PACKAGE_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
APP_BASE='/Library/Application Support/XrayProxyManager'
PLIST='/Library/LaunchDaemons/com.serjeleone.xray-proxy-manager.plist'
SERVICE='system/com.serjeleone.xray-proxy-manager'
if [[ "$(uname -s)" != Darwin ]]; then echo 'Этот установщик предназначен для macOS.' >&2; exit 1; fi
if [[ "$(sw_vers -productVersion | cut -d. -f1)" -lt 13 ]]; then echo 'Требуется macOS 13 или новее.' >&2; exit 1; fi
if [[ $EUID -ne 0 ]]; then exec sudo /bin/bash "$0" "$@"; fi
SERVICE_USER="${SUDO_USER:-}"
if [[ -z "$SERVICE_USER" || "$SERVICE_USER" == root ]]; then
  echo 'Запустите установку из Terminal своей обычной учётной записи: bash install.sh' >&2; exit 1
fi
id "$SERVICE_USER" >/dev/null
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
SERVICE_UID="$(id -u "$SERVICE_USER")"
WIFI_LABEL='com.serjeleone.xray-proxy-manager.wifi'
case "$(uname -m)" in
 arm64) PY_ARCH=aarch64; XRAY_ARCH=arm64-v8a; SB_ARCH=arm64 ;;
 x86_64)
   if [[ "$(sysctl -in sysctl.proc_translated 2>/dev/null || true)" == 1 ]]; then PY_ARCH=aarch64; XRAY_ARCH=arm64-v8a; SB_ARCH=arm64
   else PY_ARCH=x86_64; XRAY_ARCH=64; SB_ARCH=amd64; fi ;;
 *) echo 'Неизвестная архитектура процессора.' >&2; exit 1 ;;
esac
umask 022
mkdir -p "$APP_BASE" /usr/local/bin
STAGING_DIR="$(mktemp -d "$APP_BASE/.install.XXXXXX")"
trap 'rm -rf -- "$STAGING_DIR"' EXIT
mkdir -p "$STAGING_DIR/bin" "$STAGING_DIR/share/xray"
CACHE="$APP_BASE/cache"
mkdir -p "$CACHE"
field() {
  /usr/bin/plutil -extract "$1" raw -o - "$PACKAGE_DIR/dependencies.json"
}
verified() {
  [[ -f "$1" ]] && [[ "$(/usr/bin/shasum -a 256 "$1" | cut -d ' ' -f1)" == "$2" ]]
}
fetch() {
  local key="$1" name url digest tmp
  name="$(field "$key.name")"
  url="$(field "$key.url")"
  digest="$(field "$key.sha256")"
  [[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9.+_-]*$ && "$digest" =~ ^[a-f0-9]{64}$ ]] || exit 1
  if verified "$CACHE/$name" "$digest"; then return 0; fi
  echo "Загрузка: $name"
  tmp="$STAGING_DIR/download"
  /usr/bin/curl -q -fsSL --proto '=https' --proto-redir '=https' --retry 3 --connect-timeout 20 -o "$tmp" "$url"
  if ! verified "$tmp" "$digest"; then
    echo "Ошибка проверки SHA-256: $name" >&2
    exit 1
  fi
  /bin/mv -f "$tmp" "$CACHE/$name"
}
for component in cpython xray sing; do fetch "${component}_$SB_ARCH"; done
fetch cacert
/bin/cp -R "$PACKAGE_DIR/app" "$STAGING_DIR/app"
/bin/cp -R "$PACKAGE_DIR/licenses" "$STAGING_DIR/licenses"
/bin/cp "$PACKAGE_DIR/LICENSE" "$STAGING_DIR/LICENSE"
/usr/bin/tar -xzf "$CACHE/cpython-3.12.14+20260929-${PY_ARCH}-apple-darwin-install_only_stripped.tar.gz" -C "$STAGING_DIR"
/usr/bin/unzip -q "$CACHE/Xray-macos-${XRAY_ARCH}.zip" -d "$STAGING_DIR/share/xray"
/bin/mv "$STAGING_DIR/share/xray/xray" "$STAGING_DIR/bin/xray"
/usr/bin/tar -xzf "$CACHE/sing-box-1.12.25-darwin-${SB_ARCH}.tar.gz" -C "$STAGING_DIR"
/bin/mv "$STAGING_DIR/sing-box-1.12.25-darwin-${SB_ARCH}/sing-box" "$STAGING_DIR/bin/sing-box"
/bin/rm -rf "$STAGING_DIR/sing-box-1.12.25-darwin-${SB_ARCH}"
/bin/cp "$CACHE/cacert.pem" "$STAGING_DIR/share/cacert.pem"
/bin/cp "$PACKAGE_DIR/scripts/service" "$PACKAGE_DIR/scripts/xpm" "$STAGING_DIR/bin/"
/bin/chmod 755 "$STAGING_DIR/bin/"*
# Locally assembled distribution, without an Apple Developer ID signature.
# Remove quarantine only inside the installation being created.
/usr/bin/xattr -dr com.apple.quarantine "$STAGING_DIR" 2>/dev/null || true
"$STAGING_DIR/python/bin/python3.12" -I -c 'import ssl, http.server, json; print("Python готов:", ssl.OPENSSL_VERSION)'
"$STAGING_DIR/bin/xray" version
"$STAGING_DIR/bin/sing-box" version
# Build a small native AppleScriptObjC app with macOS's bundled compiler.
# No Xcode, Swift compiler or downloaded package is required.
WIFI_APP="$STAGING_DIR/XPM.app"
/usr/bin/osacompile -s -o "$WIFI_APP" "$PACKAGE_DIR/scripts/wifi-helper.applescript"
# macOS also uses the executable name in background-activity notifications.
# Rename before signing and keep Info.plist and launchd pointing to that name.
/bin/mv "$WIFI_APP/Contents/MacOS/applet" "$WIFI_APP/Contents/MacOS/XPM"
"$STAGING_DIR/python/bin/python3.12" - "$WIFI_APP/Contents/Info.plist" <<'PY'
import pathlib, plistlib, sys
p=pathlib.Path(sys.argv[1]); d=plistlib.loads(p.read_bytes())
reason='Название текущей Wi-Fi-сети нужно для автоматического выключения прокси в указанных вами сетях.'
d.update(CFBundleIdentifier='com.serjeleone.xray-proxy-manager.wifi',
         CFBundleName='XPM', CFBundleDisplayName='XPM', CFBundleExecutable='XPM',
         LSUIElement=True, NSAppSleepDisabled=True,
         NSLocationUsageDescription=reason, NSLocationWhenInUseUsageDescription=reason,
         NSLocationAlwaysAndWhenInUseUsageDescription=reason)
p.write_bytes(plistlib.dumps(d))
PY
/usr/bin/codesign --force --deep --sign - "$WIFI_APP"
SERVICE_HOME_DIR="$("$STAGING_DIR/python/bin/python3.12" -c 'import pwd,sys; print(pwd.getpwnam(sys.argv[1]).pw_dir)' "$SERVICE_USER")"
WIFI_PLIST="$SERVICE_HOME_DIR/Library/LaunchAgents/$WIFI_LABEL.plist"
/bin/chmod 755 "$STAGING_DIR"
/usr/sbin/chown -R root:wheel "$STAGING_DIR"
/bin/chmod -R go-w "$STAGING_DIR"
if [[ -e /usr/local/bin/xpm && "$(readlink /usr/local/bin/xpm || true)" != "$APP_BASE/runtime/bin/xpm" ]]; then
  echo '/usr/local/bin/xpm уже занят другой программой. Установка остановлена.' >&2; exit 1
fi
# A job can disappear from launchd before its process exits, or vice versa.
# Only inspect the exact job being updated; never kill processes by name.
job_status() {
  local target="$1" rc
  if JOB_INFO="$(launchctl print "${target}" 2>&1)"; then
    return 0
  else
    rc=$?
  fi
  case "$rc" in
    113|3) return 1 ;; # service not found / ESRCH
    *) echo "Не удалось проверить ${target} (код $rc): $JOB_INFO" >&2; exit 1 ;;
  esac
}

stop_job() {
  local target="$1" pid message deadline
  if ! job_status "${target}"; then return 0; fi
  pid="$(awk '$1 == "pid" && $2 == "=" && $3 ~ /^[1-9][0-9]*$/ {print $3; exit}' <<< "$JOB_INFO")"
  printf 'Остановка %s...\n' "${target}"
  if ! message="$(launchctl bootout "${target}" 2>&1)"; then
    # Another stop may have completed between print and bootout.
    if job_status "${target}"; then
      echo "Не удалось выгрузить ${target}: $message" >&2
      return 1
    fi
  fi
  # The daemon has ExitTimeOut=60. Allow time for launchd to reap it.
  deadline=$((SECONDS + 70))
  while job_status "${target}" || { [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; }; do
    if (( SECONDS >= deadline )); then
      echo "Не удалось дождаться остановки ${target} за 70 с. Файлы runtime не заменены." >&2
      return 1
    fi
    sleep 0.25
  done
}

start_job() {
  local target="$1" plist="$2" attempt rc message
  printf 'Регистрация %s...\n' "${target}"
  if ! launchctl enable "${target}"; then
    echo "Не удалось включить ${target}." >&2
    return 1
  fi
  for attempt in 1 2 3 4 5 6; do
    if message="$(launchctl bootstrap "${target%/*}" "$plist" 2>&1)"; then
      return 0
    else
      rc=$?
    fi
    # A previous registration can still be releasing resources. Never
    # unload an already registered job or suppress a persistent error.
    if [[ "$rc" != 5 && "$message" != *"Bootstrap failed: 5:"* ]]; then break; fi
    if (( attempt == 6 )) || job_status "${target}"; then break; fi
    echo "launchd пока не зарегистрировал ${target} (код 5). Повтор через $attempt с…" >&2
    sleep "$attempt"
  done
  echo "Ошибка регистрации ${target} ($plist), код $rc: $message" >&2
  echo "Проверка: sudo launchctl print ${target}" >&2
  return 1
}

GUI_DOMAIN="gui/$SERVICE_UID"
WIFI_SERVICE="$GUI_DOMAIN/$WIFI_LABEL"

# Prepare persistent state before stopping an existing installation.
mkdir -p "$APP_BASE/data/logs"
mkdir -p "$APP_BASE/logs"
/usr/sbin/chown "$SERVICE_USER:$SERVICE_GROUP" "$APP_BASE/logs"
/bin/chmod 700 "$APP_BASE/logs"
if [[ ! -f "$APP_BASE/data/options.json" ]]; then
 /bin/cp "$PACKAGE_DIR/options.example.json" "$APP_BASE/data/options.json"
fi
# Wait before replacing runtime or walking a data tree with active writers.
if launchctl print "$GUI_DOMAIN" >/dev/null 2>&1; then
  stop_job "$WIFI_SERVICE"
fi
stop_job "$SERVICE"
/usr/sbin/chown -R "$SERVICE_USER:$SERVICE_GROUP" "$APP_BASE/data"
/bin/chmod 700 "$APP_BASE/data" "$APP_BASE/data/logs"
/bin/chmod 600 "$APP_BASE/data/options.json"
if [[ -d "$APP_BASE/runtime.previous" ]]; then /bin/rm -rf "$APP_BASE/runtime.previous"; fi
if [[ -d "$APP_BASE/runtime" ]]; then /bin/mv "$APP_BASE/runtime" "$APP_BASE/runtime.previous"; fi
/bin/mv "$STAGING_DIR" "$APP_BASE/runtime"
# Repoint cleanup to the now-nonexistent staging pathname; never remove runtime.
"$APP_BASE/runtime/python/bin/python3.12" - "$APP_BASE" "$SERVICE_USER" "$PLIST" <<'PY'
import pathlib, plistlib, sys
base,user,path=sys.argv[1:]
payload={
 'Label':'com.serjeleone.xray-proxy-manager',
 'ProgramArguments':[base+'/runtime/bin/service'],
 'UserName':user,
 'WorkingDirectory':base+'/data',
 'RunAtLoad':True, 'KeepAlive':True, 'ThrottleInterval':10,
 'ExitTimeOut':60, 'ProcessType':'Background', 'Umask':63,
 'StandardOutPath':'/dev/null',
 'StandardErrorPath':'/dev/null',
}
pathlib.Path(path).write_bytes(plistlib.dumps(payload))
PY
/usr/sbin/chown root:wheel "$PLIST"
/bin/chmod 644 "$PLIST"
/usr/bin/plutil -lint "$PLIST"
/bin/ln -sfn "$APP_BASE/runtime/bin/xpm" /usr/local/bin/xpm
# The SSID helper belongs to the installing user's GUI session; launchd
# starts it at login. The proxy itself remains a system LaunchDaemon.
mkdir -p "$SERVICE_HOME_DIR/Library/LaunchAgents"
"$APP_BASE/runtime/python/bin/python3.12" - "$APP_BASE" "$WIFI_PLIST" <<'PY'
import pathlib, plistlib, sys
base,path=sys.argv[1:]
payload={
 'Label':'com.serjeleone.xray-proxy-manager.wifi',
 'ProgramArguments':[base+'/runtime/XPM.app/Contents/MacOS/XPM'],
 'RunAtLoad':True, 'KeepAlive':True, 'ThrottleInterval':10,
 'LimitLoadToSessionType':'Aqua', 'Umask':63,
 'StandardOutPath':'/dev/null', 'StandardErrorPath':'/dev/null',
}
pathlib.Path(path).write_bytes(plistlib.dumps(payload))
PY
/usr/sbin/chown "$SERVICE_USER:$SERVICE_GROUP" "$SERVICE_HOME_DIR/Library/LaunchAgents" "$WIFI_PLIST"
/bin/chmod 644 "$WIFI_PLIST"
/usr/bin/plutil -lint "$WIFI_PLIST"
# Start the proxy first, even if the GUI helper cannot be registered.
start_job "$SERVICE" "$PLIST"
if launchctl print "$GUI_DOMAIN" >/dev/null 2>&1; then
  launchctl asuser "$SERVICE_UID" /usr/bin/sudo -u "$SERVICE_USER" /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP_BASE/runtime/XPM.app" || true
  start_job "$WIFI_SERVICE" "$WIFI_PLIST"
else
  echo 'Wi-Fi-помощник запустится при входе в вашу учётную запись macOS.'
fi
echo 'Сервис установлен. Ожидание веб-интерфейса…'
ready=0
for attempt in {1..30}; do
 if /usr/bin/curl --noproxy '*' -fsS --connect-timeout 1 --max-time 3 http://127.0.0.1:8080/api/status >/dev/null 2>&1; then ready=1; break; fi
 sleep 1
done
if [[ "$ready" == 1 ]]; then
 echo 'Готово: http://127.0.0.1:8080'
 echo 'Прокси: IP-адрес этого Mac, порт 1080, SOCKS5 или HTTP.'
else
 echo 'launchd загружен, но веб-интерфейс пока не отвечает. Выполните: xpm logs' >&2
 exit 1
fi
