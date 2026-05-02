@echo off
setlocal
title Jarvis
color 0B
mode con: cols=100 lines=28
cls
prompt JARVIS$S$G$S
set "JARVIS_SAUDACAO=Ola"
for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "$h=(Get-Date).Hour; if($h -lt 6){'Boa madrugada'} elseif($h -lt 12){'Bom dia'} elseif($h -lt 18){'Boa tarde'} else {'Boa noite'}"`) do set "JARVIS_SAUDACAO=%%i"
for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "$c=[System.Globalization.CultureInfo]::GetCultureInfo('pt-BR'); $now=Get-Date; $dia=$now.ToString('dddd',$c).ToLower(); 'Sao {0} de {1}, {2}. Como voce esta hoje?' -f $now.ToString('HH:mm'), $dia, $now.ToString('dd/MM/yyyy')"` ) do set "JARVIS_NOW=%%i"

echo.
echo   =================================================================================================
echo.
echo        J A R V I S   C O N S O L E
echo.
echo        %JARVIS_SAUDACAO%, Senhor.
echo        Sistema pronto para receber comandos.
echo.
echo        %JARVIS_NOW%
echo.
echo   =================================================================================================
echo.
