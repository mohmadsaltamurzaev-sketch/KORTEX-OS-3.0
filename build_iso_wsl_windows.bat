@echo off
title KORTEX OS 3.0 — Сборка ISO через WSL2
echo Запуск сборки KORTEX_OS_3.0.iso через WSL (Ubuntu/Debian)...
echo Если WSL ещё не установлен, откройте PowerShell от имени администратора и выполните: wsl --install
echo.
wsl -e bash -c "sudo bash ./build_kortex_iso.sh"
pause
