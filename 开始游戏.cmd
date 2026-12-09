@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Aim Trainer

rem ---- locate Python ----
set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)

if not defined PY (
  echo.
  echo  [!] Python was not found.
  echo      Install Python 3.10 or newer: https://www.python.org/downloads/
  echo      Tick "Add python.exe to PATH" during setup, then run this file again.
  echo.
  pause
  exit /b 1
)

rem ---- dependencies ----
!PY! -c "import pygame, OpenGL" >nul 2>nul
if errorlevel 1 (
  echo.
  echo  [*] First run: installing pygame-ce and PyOpenGL ...
  !PY! -m pip install --user -r requirements.txt
  if errorlevel 1 (
    echo.
    echo  [!] Install failed. Try manually:
    echo      !PY! -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
  )
)

rem ---- start ----
!PY! aim_trainer3d.py
if errorlevel 1 (
  echo.
  echo  [!] The game exited with an error. Screenshot this window when reporting.
  pause
)
