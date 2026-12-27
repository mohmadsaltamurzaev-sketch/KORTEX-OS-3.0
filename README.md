# KORTEX OS 3.0

Гибридный загрузочный образ **KORTEX OS 3.0** (BIOS + UEFI) на базе **Debian Bookworm (`amd64`)** с сохранённой монохромной оболочкой `kortex_os.html` и локальным системным бэкендом `kortexd.py`.

## Скачать готовый ISO

Готовый образ `KORTEX_OS_3.0.iso` загружен в **Releases → `v3.0.0`**:
- **Размер:** `942 792 704` байт (~`900 MiB`)
- **SHA-256:** `A1FF51EF8B421FF6D071FE68FC43EA840CB406CD5D3671BC893AF2E6504A1D38`

## Запись на флешку (Rufus)

1. Выберите скачанный **`KORTEX_OS_3.0.iso`**.
2. Схема раздела: **MBR**, целевая система: **BIOS (или UEFI-CSM)** (или GPT для чистого UEFI).
3. Режим записи: **ISO-образа** (при проблемах на старых Legacy BIOS попробуйте **DD-образа**).
4. После записи обязательно дождитесь 100% завершения и выполните **«Безопасное извлечение»**.

## Пункты меню GRUB

- **`KORTEX OS 3.0 (Live USB & Laptop Installer)`** — стандартный запуск.
- **`KORTEX OS 3.0 (Safe Graphics / nomodeset)`** — безопасный видеорежим для старых ноутбуков.
- **`KORTEX OS 3.0 (Console Installer / Recovery)`** — консольный режим восстановления/установки.

## Что внутри

- **Оболочка:** `kortex_os.html` (автологин `kortex` + `Xorg` + `Openbox` + `Chromium --kiosk file:///opt/kortex-os/index.html`).
- **Бэкенд:** `system/kortexd.py` (`http://127.0.0.1:7777`) — терминал (`/api/exec`), проводник (`/api/fs/*`), монитор системы (`/api/info`), магазин приложений (`/api/store`).
- **Пакеты и драйверы:** `pipewire`, `pipewire-pulse`, `wireplumber`, `mesa-vulkan-drivers`, `xserver-xorg-video-intel`, `wireless-tools`, `rfkill`, `flatpak` (`1.16.6`), `ca-certificates`.

## Диагностика при `This Live System image failed to boot`

Если ошибка появляется на реальном ноутбуке, в консоли `(initramfs)` проверьте:

```sh
ls -lh /run/live/medium/live/
head -c 4 /run/live/medium/live/filesystem.squashfs; echo
```

В начале файла должно вывестись `hsqs`, а размер `filesystem.squashfs` должен быть `856 862 720` байт (~`817M`).
