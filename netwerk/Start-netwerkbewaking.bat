@echo off
title Netwerkbewaking
rem Start de netwerkmonitor en de ontvanger voor het routerlogboek in twee vensters.
rem Handig om het eerst even te proberen. Voor altijd aan (ook na herstart van de pc):
rem rechtsklik op Installeer-netwerkbewaking.ps1 > Uitvoeren met PowerShell, als administrator.
rem Let op: de ontvanger heeft poort 514 nodig; draait de geplande taak al, dan lukt dit niet.

start "Netwerkmonitor" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0netwerk-monitor.ps1"
start "Routerlogboek" powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0syslog-ontvanger.ps1"
