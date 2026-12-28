# Xray Proxy Manager для macOS

macOS 13+, Intel или Apple Silicon. В комплекте — менеджер, локальная веб-панель и помощник XPM для паузы в выбранных сетях Wi-Fi. Установщик скачивает Python, Xray-core, sing-box и сертификаты, проверяет SHA-256 и сохраняет их в кэше.

**Установка и обновление:** распакуйте [ZIP ветки macos](https://github.com/serjeleone/xray-proxy-manager/archive/refs/heads/macos.zip), откройте Terminal в распакованной папке и выполните `bash install.sh`. Настройки и подписка сохраняются.

Служба запускается автоматически. Откройте [панель](http://127.0.0.1:8080), сохраните подписку и нажмите «Обновить». SOCKS5/HTTP — адрес Mac, порт 1080. Для определения Wi-Fi разрешите XPM доступ к геопозиции.

Управление: `xpm status`, `xpm stop`, `xpm start`, `xpm restart`. Проверка Xray-core — раз в сутки, установка по подтверждению в панели. Параметры `xray_core_*` из `options.example.json` можно менять в `/Library/Application Support/XrayProxyManager/data/options.json` с последующим перезапуском.

[История изменений](app/CHANGELOG.md) · Удаление: `bash uninstall.sh`.
