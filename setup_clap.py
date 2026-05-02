#!/usr/bin/env python3
"""
setup_clap.py - Configuracao inicial do sistema de deteccao de palmas

Execute uma unica vez (como administrador e recomendado para o Task Scheduler):
  python setup_clap.py
"""

import os
import subprocess
import sys
import winreg
from pathlib import Path

# Caminhos
SCRIPT_DIR = Path(__file__).parent.resolve()
MAIN_SCRIPT = SCRIPT_DIR / "clap_launcher.py"
REQ_FILE = SCRIPT_DIR / "requirements.txt"
ICON_FILE = SCRIPT_DIR / "jarvis_icon.ico"
TASK_NAME = "ClapLauncher"

PYTHON_EXE = Path(sys.executable)
PYTHONW_EXE = PYTHON_EXE.parent / "pythonw.exe"


def get_desktop() -> Path:
    """Retorna o caminho real da Area de Trabalho (funciona com OneDrive)."""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        )
        desktop_path, _ = winreg.QueryValueEx(key, "Desktop")
        winreg.CloseKey(key)
        return Path(desktop_path)
    except Exception:
        return Path(os.environ.get("USERPROFILE", "")) / "Desktop"


def section(title: str) -> None:
    sep = "=" * 56
    print(f"\n{sep}")
    print(f"  {title}")
    print(sep)


def _ps_single_quote(value: str) -> str:
    return value.replace("'", "''")


def step_install_deps() -> None:
    section("PASSO 1 - Instalar dependencias Python")
    result = subprocess.run(
        [str(PYTHON_EXE), "-m", "pip", "install", "-r", str(REQ_FILE)],
        text=True,
    )
    if result.returncode != 0:
        print("\nERRO: falha ao instalar dependencias.")
        print("Verifique sua conexao com a internet e tente novamente.")
        sys.exit(1)
    print("\n[OK] Dependencias instaladas com sucesso.")


def step_calibration() -> None:
    section("PASSO 2 - Calibracao do microfone")
    print("A calibracao sera feita de forma interativa.")
    print("Siga as instrucoes que aparecerao na tela.\n")
    result = subprocess.run([str(PYTHON_EXE), str(MAIN_SCRIPT), "--calibrar"])
    if result.returncode != 0:
        print("\nERRO: calibracao falhou. Verifique o microfone e tente novamente.")
        sys.exit(1)


def step_task_scheduler() -> None:
    section("PASSO 3 - Configurar Task Scheduler (boot automatico)")

    runner = str(PYTHONW_EXE) if PYTHONW_EXE.exists() else str(PYTHON_EXE)
    tr_cmd = f'"{runner}" "{MAIN_SCRIPT}" --background'
    username = os.environ.get("USERNAME", "")

    print(f"Comando da tarefa: {tr_cmd}")
    print(f"Gatilho: no logon do usuario '{username}'")
    print(f"Modo   : oculto, sem barra de tarefas, por ate 90 segundos")
    print()

    ps_script = (
        f"$action = New-ScheduledTaskAction -Execute '{_ps_single_quote(runner)}' "
        f"-Argument '\"{_ps_single_quote(str(MAIN_SCRIPT))}\" --background'; "
        f"$trigger = New-ScheduledTaskTrigger -AtLogOn -User '{_ps_single_quote(username)}'; "
        "$settings = New-ScheduledTaskSettingsSet "
        "-AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 2) "
        "-MultipleInstances IgnoreNew; "
        f"$principal = New-ScheduledTaskPrincipal -UserId '{_ps_single_quote(username)}' "
        "-LogonType Interactive -RunLevel Limited; "
        "$task = New-ScheduledTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal; "
        f"Register-ScheduledTask -TaskName '{_ps_single_quote(TASK_NAME)}' -InputObject $task -Force | Out-Null"
    )

    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
    )

    if result.returncode == 0:
        print(f"[OK] Tarefa '{TASK_NAME}' criada no Task Scheduler.")
        print("     O script sera executado automaticamente a cada login.")
        print("     Ele roda escondido por ate 90 segundos e encerra sozinho.")
    else:
        stderr = result.stderr.strip()
        print("[AVISO] Nao foi possivel criar a tarefa automaticamente.")
        print(f"        Erro: {stderr}")
        print()
        print("  Crie a tarefa manualmente no Task Scheduler:")
        print(f"  - Nome   : {TASK_NAME}")
        print(f"  - Acao   : {tr_cmd}")
        print("  - Gatilho: Ao fazer logon (usuario atual)")
        print("  - Config : permitir bateria e nao parar ao trocar para bateria")


def step_bat_file() -> None:
    section("PASSO 4 - Criar atalho na Area de Trabalho")

    desktop = get_desktop()
    bat_path = desktop / "Detectar Palmas.bat"
    lnk_path = desktop / "Jarvis.lnk"

    content = (
        "@echo off\r\n"
        "title Jarvis\r\n"
        f'cd /d "{SCRIPT_DIR}"\r\n'
        "color 0B\r\n"
        "cls\r\n"
        "echo.\r\n"
        "echo            INICIANDO SISTEMA...\r\n"
        "echo.\r\n"
        f'python "{MAIN_SCRIPT}"\r\n'
        'set "JARVIS_EXIT=%ERRORLEVEL%"\r\n'
        'if "%JARVIS_EXIT%"=="0" exit /b 0\r\n'
        "echo.\r\n"
        'if "%JARVIS_EXIT%"=="2" echo Nenhuma dupla palma foi detectada nesta sessao.\r\n'
        'if not "%JARVIS_EXIT%"=="2" echo Ocorreu um problema ao executar o Jarvis.\r\n'
        "pause\r\n"
    )
    bat_path.write_bytes(content.encode("ascii"))
    subprocess.run(["attrib", "+h", str(bat_path)], capture_output=True)

    shortcut_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{_ps_single_quote(str(lnk_path))}'); "
        f"$sc.TargetPath = '{_ps_single_quote(str(bat_path))}'; "
        f"$sc.WorkingDirectory = '{_ps_single_quote(str(SCRIPT_DIR))}'; "
        f"$sc.IconLocation = '{_ps_single_quote(str(ICON_FILE if ICON_FILE.exists() else Path('%SystemRoot%/System32/cmd.exe')))},0'; "
        "$sc.Save()"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", shortcut_script],
        capture_output=True,
        text=True,
    )

    if result.returncode == 0:
        print(f"[OK] Atalho criado: {lnk_path}")
        print(f"     O launcher real foi ocultado em: {bat_path}")
        print("     Use o atalho 'Jarvis' na Area de Trabalho.")
    else:
        print(f"[AVISO] O .bat foi criado em: {bat_path}")
        print("        Nao foi possivel criar o atalho 'Jarvis'.")
        stderr = result.stderr.strip()
        if stderr:
            print(f"        Erro: {stderr}")
        print("        Voce ainda pode executar o .bat manualmente.")


def main() -> None:
    sep = "=" * 56
    print(f"\n{sep}")
    print("      SETUP - SISTEMA DE DETECCAO DE PALMAS")
    print("                     Jarvis")
    print(sep)

    if not MAIN_SCRIPT.exists():
        print(f"\nERRO: Script principal nao encontrado: {MAIN_SCRIPT}")
        sys.exit(1)

    if not REQ_FILE.exists():
        print(f"\nERRO: requirements.txt nao encontrado: {REQ_FILE}")
        sys.exit(1)

    step_install_deps()
    step_calibration()
    step_task_scheduler()
    step_bat_file()

    print(f"\n{sep}")
    print("  SETUP CONCLUIDO!")
    print(sep)
    print(f"\n  Tarefa automatica : '{TASK_NAME}' (Task Scheduler, no login)")
    print("  Atalho manual     : 'Jarvis' na Area de Trabalho")
    print("\n  Para recalibrar   : python clap_launcher.py --calibrar")
    print(f"  Log de erros      : {SCRIPT_DIR / 'clap_error.log'}")
    print()
    input("Pressione ENTER para fechar...")


if __name__ == "__main__":
    main()
