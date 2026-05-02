#!/usr/bin/env python3
"""
clap_launcher.py - Sistema de deteccao de palmas (Jarvis)

Uso:
  python clap_launcher.py               -> modo interativo
  python clap_launcher.py --calibrar    -> forca nova calibracao
  python clap_launcher.py --debug       -> mostra metricas em tempo real
  pythonw clap_launcher.py --background -> modo silencioso (Task Scheduler)
"""

import json
import locale
import logging
import os
import re
import subprocess
import sys
import time
import winreg
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import sounddevice as sd

# Paths
SCRIPT_DIR = Path(__file__).parent.resolve()
PROFILE_FILE = SCRIPT_DIR / "clap_profile.json"
LOG_FILE = SCRIPT_DIR / "clap_error.log"

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.ERROR,
    format="%(asctime)s %(levelname)s %(message)s",
)

# Audio parameters
SAMPLE_RATE = 44100
BLOCK_SIZE = 256
LISTEN_DURATION = 90
CLAP_MIN_WINDOW = 0.30
CLAP_MAX_WINDOW = 1.50
CLAP_COOLDOWN = 0.28
BG_ALPHA = 0.992
CALIBRATION_BG_SECONDS = 2.5
CALIBRATION_CLAP_SECONDS = 1.0
CALIBRATION_MAX_RETRIES = 3
PROFILE_VERSION = 3
EPSILON = 1e-9

YOUTUBE_URL = "https://music.youtube.com/watch?v=b3-QqGVt-tM&t=30"

_APPDATA = Path(os.environ.get("APPDATA", ""))
_LAPPDATA = Path(os.environ.get("LOCALAPPDATA", ""))

APP_CANDIDATES: Dict[str, List[Path]] = {
    "spotify": [
        _APPDATA / "Spotify" / "Spotify.exe",
        _LAPPDATA / "Microsoft" / "WindowsApps" / "Spotify.exe",
    ],
    "claude": [
        _LAPPDATA / "AnthropicClaude" / "claude.exe",
        _LAPPDATA / "Programs" / "Claude" / "Claude.exe",
        _LAPPDATA / "Claude" / "Claude.exe",
        _APPDATA / "Claude" / "Claude.exe",
        Path("C:/Program Files/Claude/Claude.exe"),
        Path("C:/Program Files (x86)/Claude/Claude.exe"),
        _LAPPDATA / "Microsoft" / "WindowsApps" / "Claude.exe",
        _LAPPDATA / "Microsoft" / "WindowsApps" / "claude.exe",
    ],
    "vscode": [
        _LAPPDATA / "Programs" / "Microsoft VS Code" / "Code.exe",
        Path("C:/Program Files/Microsoft VS Code/Code.exe"),
        Path("C:/Program Files (x86)/Microsoft VS Code/Code.exe"),
    ],
    "edge": [
        Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
        Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe"),
    ],
}

_REGISTRY_NAMES: Dict[str, List[str]] = {
    "claude": ["claude.exe", "Claude.exe"],
    "spotify": ["Spotify.exe"],
    "vscode": ["Code.exe"],
    "edge": ["msedge.exe"],
}

_STORE_APP_HINTS: Dict[str, List[str]] = {
    "claude": ["Claude"],
}


def _find_via_registry(exe_names: List[str]) -> Optional[str]:
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for exe in exe_names:
            try:
                key = winreg.OpenKey(hive, f"{base}\\{exe}")
                val, _ = winreg.QueryValueEx(key, "")
                winreg.CloseKey(key)
                path = Path(val.strip('"'))
                if path.exists():
                    return str(path)
            except OSError:
                pass
    return None


def _find_claude_deep() -> Optional[str]:
    base = _APPDATA / "Claude" / "claude-code"
    if not base.exists():
        return None
    for candidate in sorted(base.iterdir(), reverse=True):
        exe = candidate / "claude.exe"
        if exe.exists():
            return str(exe)
    return None


def _decode_subprocess_output(data: bytes) -> str:
    encodings = []
    preferred = locale.getpreferredencoding(False)
    if preferred:
        encodings.append(preferred)
    encodings.extend(["utf-8", "utf-8-sig", "utf-16", "cp1252", "cp850", "latin-1"])

    seen = set()
    for encoding in encodings:
        if encoding in seen:
            continue
        seen.add(encoding)
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _find_store_app_id(app_names: List[str]) -> Optional[str]:
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            check=True,
        )
    except Exception as exc:
        logging.error("Falha ao consultar apps da Microsoft Store: %s", exc)
        return None

    stdout = _decode_subprocess_output(completed.stdout or b"").strip()
    if not stdout:
        return None

    try:
        apps = json.loads(stdout)
    except json.JSONDecodeError as exc:
        logging.error("Falha ao decodificar Get-StartApps: %s", exc)
        return None

    if isinstance(apps, dict):
        apps = [apps]

    for app in apps:
        name = str(app.get("Name", "")).strip()
        app_id = str(app.get("AppID", "")).strip()
        if not name or not app_id:
            continue
        if any(re.search(re.escape(expected), name, re.IGNORECASE) for expected in app_names):
            return f"shell:AppsFolder\\{app_id}"
    return None


def find_app(key: str) -> Optional[str]:
    for path in APP_CANDIDATES.get(key, []):
        if path.exists():
            return str(path)

    reg = _REGISTRY_NAMES.get(key, [])
    if reg:
        found = _find_via_registry(reg)
        if found:
            return found

    store_hints = _STORE_APP_HINTS.get(key, [])
    if store_hints:
        found = _find_store_app_id(store_hints)
        if found:
            return found

    if key == "claude":
        found = _find_claude_deep()
        if found:
            return found

    return None


def check_microphone() -> bool:
    try:
        sd.check_input_settings(samplerate=SAMPLE_RATE, channels=1, dtype="float32")
        return True
    except Exception as exc:
        logging.error("Microfone inacessivel: %s", exc)
        return False


def _flatten_audio(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim == 2:
        arr = arr[:, 0]
    return arr.reshape(-1)


def _block_metrics(samples: np.ndarray, block_size: int = BLOCK_SIZE) -> Tuple[np.ndarray, np.ndarray]:
    mono = _flatten_audio(samples)
    if mono.size == 0:
        return np.asarray([0.0], dtype=np.float32), np.asarray([0.0], dtype=np.float32)

    peaks: List[float] = []
    rms_values: List[float] = []
    for start in range(0, mono.size, block_size):
        block = mono[start:start + block_size]
        if block.size == 0:
            continue
        abs_block = np.abs(block)
        peaks.append(float(np.max(abs_block)))
        rms_values.append(float(np.sqrt(np.mean(block * block))))

    if not peaks:
        return np.asarray([0.0], dtype=np.float32), np.asarray([0.0], dtype=np.float32)

    return np.asarray(peaks, dtype=np.float32), np.asarray(rms_values, dtype=np.float32)


def _record_audio(seconds: float) -> np.ndarray:
    frames = max(1, int(seconds * SAMPLE_RATE))
    recording = sd.rec(frames, samplerate=SAMPLE_RATE, channels=1, dtype="float32")
    sd.wait()
    return recording


def _capture_clap_sample(index: int, noise_peak: float, noise_rms: float) -> Tuple[float, float]:
    last_peak = 0.0
    last_rms = 0.0

    for attempt in range(1, CALIBRATION_MAX_RETRIES + 1):
        input(f"  [ENTER] -> Palma {index}/5 ")
        time.sleep(0.05)
        recording = _record_audio(CALIBRATION_CLAP_SECONDS)
        peaks, rms_values = _block_metrics(recording)
        last_peak = float(np.max(peaks))
        last_rms = float(np.max(rms_values))

        strong_enough = (
            last_peak >= noise_peak * 1.35
            or last_rms >= noise_rms * 1.65
        )

        if strong_enough:
            print(f"           [OK] pico={last_peak:.4f}  rms={last_rms:.4f}")
            return last_peak, last_rms

        print(f"           [AVISO] pico={last_peak:.4f}  rms={last_rms:.4f}")
        if attempt < CALIBRATION_MAX_RETRIES:
            print("           Palma fraca ou muito parecida com ruido. Tente novamente.")

    print("           [OK] Usando a ultima amostra capturada.")
    return last_peak, last_rms


def _derive_profile(
    noise_peak: float,
    noise_rms: float,
    clap_peaks: List[float],
    clap_rms_values: List[float],
    calibrated_at: Optional[str] = None,
) -> dict:
    clap_peak_ref = float(np.percentile(clap_peaks, 50))
    clap_rms_ref = float(np.percentile(clap_rms_values, 50))

    peak_ratio = clap_peak_ref / max(noise_peak, EPSILON)
    rms_ratio = clap_rms_ref / max(noise_rms, EPSILON)

    peak_rise_mult = float(np.clip(peak_ratio * 0.40, 2.0, 3.3))
    rms_rise_mult = float(np.clip(rms_ratio * 0.30, 1.20, 2.0))
    detect_peak_threshold = float(max(noise_peak * 2.4, clap_peak_ref * 0.42))
    detect_rms_threshold = float(max(noise_rms * 1.9, clap_rms_ref * 0.38))
    sharpness_ref = clap_peak_ref / max(clap_rms_ref, EPSILON)
    sharpness_min = float(np.clip(sharpness_ref * 0.92, 1.00, 1.08))

    return {
        "profile_version": PROFILE_VERSION,
        "noise_floor": noise_peak,
        "noise_peak": noise_peak,
        "noise_rms": noise_rms,
        "min_peak": float(np.min(clap_peaks)),
        "avg_peak": float(np.mean(clap_peaks)),
        "peaks": clap_peaks,
        "clap_rms_values": clap_rms_values,
        "clap_peak_ref": clap_peak_ref,
        "clap_rms_ref": clap_rms_ref,
        "peak_rise_mult": peak_rise_mult,
        "rms_rise_mult": rms_rise_mult,
        "detect_peak_threshold": detect_peak_threshold,
        "detect_rms_threshold": detect_rms_threshold,
        "sharpness_min": sharpness_min,
        "rise_mult": peak_rise_mult,
        "calibrated_at": calibrated_at or datetime.now().isoformat(),
    }


def _build_profile(
    noise_peaks: np.ndarray,
    noise_rms_values: np.ndarray,
    clap_peaks: List[float],
    clap_rms_values: List[float],
) -> dict:
    noise_peak = float(np.percentile(noise_peaks, 80))
    noise_rms = float(np.percentile(noise_rms_values, 85))
    return _derive_profile(noise_peak, noise_rms, clap_peaks, clap_rms_values)


def _upgrade_profile(profile: dict) -> Optional[dict]:
    clap_peaks = profile.get("peaks")
    clap_rms_values = profile.get("clap_rms_values")
    if not isinstance(clap_peaks, list) or not isinstance(clap_rms_values, list):
        return None
    if not clap_peaks or not clap_rms_values:
        return None

    try:
        noise_peak = float(profile.get("noise_peak", profile.get("noise_floor", 0.0)))
        noise_rms = float(profile.get("noise_rms", 0.0))
        clap_peaks_f = [float(value) for value in clap_peaks]
        clap_rms_f = [float(value) for value in clap_rms_values]
    except (TypeError, ValueError):
        return None

    if noise_peak <= 0 or noise_rms <= 0:
        return None

    upgraded = _derive_profile(
        noise_peak,
        noise_rms,
        clap_peaks_f,
        clap_rms_f,
        calibrated_at=profile.get("calibrated_at"),
    )
    PROFILE_FILE.write_text(json.dumps(upgraded, indent=2, ensure_ascii=False), encoding="utf-8")
    return upgraded


def _profile_is_valid(profile: dict) -> bool:
    required = [
        "profile_version",
        "noise_peak",
        "noise_rms",
        "clap_peak_ref",
        "clap_rms_ref",
        "detect_peak_threshold",
        "detect_rms_threshold",
        "peak_rise_mult",
        "rms_rise_mult",
        "sharpness_min",
    ]
    if any(key not in profile for key in required):
        return False

    if int(profile.get("profile_version", 0)) < PROFILE_VERSION:
        return False

    try:
        noise_peak = float(profile["noise_peak"])
        noise_rms = float(profile["noise_rms"])
        clap_peak_ref = float(profile["clap_peak_ref"])
        clap_rms_ref = float(profile["clap_rms_ref"])
        detect_peak_threshold = float(profile["detect_peak_threshold"])
        detect_rms_threshold = float(profile["detect_rms_threshold"])
        peak_rise_mult = float(profile["peak_rise_mult"])
        rms_rise_mult = float(profile["rms_rise_mult"])
        sharpness_min = float(profile["sharpness_min"])
    except (TypeError, ValueError):
        return False

    if min(
        noise_peak,
        noise_rms,
        clap_peak_ref,
        clap_rms_ref,
        detect_peak_threshold,
        detect_rms_threshold,
        peak_rise_mult,
        rms_rise_mult,
        sharpness_min,
    ) <= 0:
        return False

    if clap_peak_ref <= noise_peak * 1.12:
        return False
    if clap_rms_ref <= noise_rms * 1.08:
        return False
    if detect_peak_threshold <= noise_peak * 1.10:
        return False
    if detect_rms_threshold <= noise_rms * 1.05:
        return False

    return True


def run_calibration() -> dict:
    sep = "=" * 56
    print(f"\n{sep}")
    print("  CALIBRACAO - SISTEMA DE DETECCAO DE PALMAS")
    print(f"{sep}\n")

    print("Etapa 1/2 - Medir ruido de fundo")
    print(f"  Fique em silencio por {CALIBRATION_BG_SECONDS:.1f} segundos...", end="", flush=True)
    background = _record_audio(CALIBRATION_BG_SECONDS)
    noise_peaks, noise_rms_values = _block_metrics(background)
    noise_peak = float(np.percentile(noise_peaks, 80))
    noise_rms = float(np.percentile(noise_rms_values, 85))
    print(f" OK  (pico={noise_peak:.4f}  rms={noise_rms:.4f})\n")

    print("Etapa 2/2 - Capturar 5 palmas")
    print("  Bata uma palma forte logo apos cada ENTER.\n")

    clap_peaks: List[float] = []
    clap_rms_values: List[float] = []
    for i in range(1, 6):
        peak, rms_value = _capture_clap_sample(i, noise_peak, noise_rms)
        clap_peaks.append(peak)
        clap_rms_values.append(rms_value)
        time.sleep(0.25)

    profile = _build_profile(noise_peaks, noise_rms_values, clap_peaks, clap_rms_values)
    PROFILE_FILE.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")

    peak_ratio = profile["clap_peak_ref"] / max(profile["noise_peak"], EPSILON)
    print("\n[OK] Calibracao concluida!")
    print(
        f"     ruido: pico={profile['noise_peak']:.4f}  rms={profile['noise_rms']:.4f}"
    )
    print(
        f"     palma ref: pico={profile['clap_peak_ref']:.4f}  rms={profile['clap_rms_ref']:.4f}"
    )
    print(
        f"     limiar: pico>={profile['detect_peak_threshold']:.4f}  "
        f"rms>={profile['detect_rms_threshold']:.4f}"
    )
    print(
        f"     razao de pico={peak_ratio:.1f}x  janela={CLAP_MIN_WINDOW:.1f}s a {CLAP_MAX_WINDOW:.1f}s"
    )
    print(f"     Perfil salvo em: {PROFILE_FILE}\n")
    return profile


def _open(name: str, path: Optional[str]) -> None:
    if path:
        if path.startswith("shell:AppsFolder\\"):
            subprocess.Popen(["explorer.exe", path])
        else:
            subprocess.Popen([path])
        print(f"  [OK] {name}: {path}")
    else:
        logging.error("%s nao encontrado.", name)
        print(f"  [--] {name}: nao encontrado (verifique {LOG_FILE})")


def launch_apps() -> None:
    print("\nAbrindo aplicativos (intervalo de 3s entre cada):\n")

    _open("Claude", find_app("claude"))
    time.sleep(3)

    edge = find_app("edge")
    if edge:
        subprocess.Popen([edge, YOUTUBE_URL])
        print(f"  [OK] YouTube Music: {YOUTUBE_URL}")
    else:
        subprocess.Popen(f'start msedge "{YOUTUBE_URL}"', shell=True)
        print(f"  [OK] YouTube Music (via start): {YOUTUBE_URL}")
    time.sleep(3)

    cmd_bat = SCRIPT_DIR / "cmd_jarvis.bat"
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 3
    subprocess.Popen(
        ["cmd", "/k", str(cmd_bat)],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        startupinfo=startupinfo,
    )
    print("  [OK] CMD: tela cheia com color b")


def listen_for_claps(profile: dict, silent: bool = False, debug: bool = False) -> bool:
    bg_peak = float(profile.get("noise_peak", profile.get("noise_floor", 0.01)))
    bg_rms = float(profile.get("noise_rms", max(bg_peak * 0.45, 0.005)))
    detect_peak_floor = float(
        profile.get("detect_peak_threshold", max(bg_peak * 2.0, float(profile.get("min_peak", bg_peak * 2.8)) * 0.58))
    )
    detect_rms_floor = float(
        profile.get("detect_rms_threshold", max(bg_rms * 1.45, float(profile.get("clap_rms_ref", bg_rms * 2.4)) * 0.52))
    )
    peak_rise_mult = float(profile.get("peak_rise_mult", max(float(profile.get("rise_mult", 2.5)), 2.4)))
    rms_rise_mult = float(profile.get("rms_rise_mult", 1.5))
    sharpness_min = float(profile.get("sharpness_min", 1.2))

    if not silent:
        print(f"\nOuvindo palmas por {LISTEN_DURATION}s")
        print(
            f"  pico>={detect_peak_floor:.4f}  rms>={detect_rms_floor:.4f}  "
            f"janela={CLAP_MIN_WINDOW:.1f}s a {CLAP_MAX_WINDOW:.1f}s"
        )
        print("  Bata 2 palmas bem secas, com intervalo natural.\n")

    state = {
        "bg_peak": bg_peak,
        "bg_rms": bg_rms,
        "last_clap_time": None,
        "cooldown_until": 0.0,
        "clap_count": 0,
        "triggered": False,
    }

    def audio_callback(indata: np.ndarray, frames: int, time_info, status) -> None:
        del frames, time_info
        if status:
            logging.error("Status do stream de audio: %s", status)

        if state["triggered"]:
            return

        samples = _flatten_audio(indata)
        peak = float(np.max(np.abs(samples)))
        rms = float(np.sqrt(np.mean(samples * samples)))
        sharpness = peak / max(rms, EPSILON)
        now = time.monotonic()

        dynamic_peak_threshold = max(detect_peak_floor, state["bg_peak"] * peak_rise_mult)
        dynamic_rms_threshold = max(detect_rms_floor, state["bg_rms"] * rms_rise_mult)

        quiet_peak_limit = max(detect_peak_floor * 0.65, state["bg_peak"] * 1.35)
        quiet_rms_limit = max(detect_rms_floor * 0.65, state["bg_rms"] * 1.25)
        if peak < quiet_peak_limit and rms < quiet_rms_limit:
            state["bg_peak"] = BG_ALPHA * state["bg_peak"] + (1.0 - BG_ALPHA) * peak
            state["bg_rms"] = BG_ALPHA * state["bg_rms"] + (1.0 - BG_ALPHA) * rms

        if debug:
            close_to_threshold = (
                peak >= dynamic_peak_threshold * 0.70
                or rms >= dynamic_rms_threshold * 0.70
            )
            if close_to_threshold:
                peak_ratio = peak / max(state["bg_peak"], EPSILON)
                rms_ratio = rms / max(state["bg_rms"], EPSILON)
                print(
                    f"\r  peak={peak:.4f}/{dynamic_peak_threshold:.4f} "
                    f"rms={rms:.4f}/{dynamic_rms_threshold:.4f} "
                    f"sharp={sharpness:.2f} peakx={peak_ratio:.1f} rmsx={rms_ratio:.1f}   ",
                    end="",
                    flush=True,
                )

        if now < state["cooldown_until"]:
            return

        is_candidate = (
            peak >= dynamic_peak_threshold
            and rms >= (dynamic_rms_threshold * 0.72)
            and sharpness >= sharpness_min
        )
        if not is_candidate:
            return

        state["cooldown_until"] = now + CLAP_COOLDOWN

        prev = state["last_clap_time"]
        if prev is not None:
            gap = now - prev
            if gap < CLAP_MIN_WINDOW:
                return
            if gap <= CLAP_MAX_WINDOW:
                state["triggered"] = True
                return

        state["last_clap_time"] = now
        state["clap_count"] += 1

    deadline = time.monotonic() + LISTEN_DURATION
    last_reported = 0

    try:
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            blocksize=BLOCK_SIZE,
            dtype="float32",
            callback=audio_callback,
        ):
            while time.monotonic() < deadline:
                if state["triggered"]:
                    if not silent:
                        print("\n[DETECCAO] Dupla palma! Abrindo aplicativos...")
                    launch_apps()
                    return True
                if not silent and state["clap_count"] > last_reported:
                    last_reported = state["clap_count"]
                    print(
                        f"  [Palma {last_reported}] Bata a proxima entre "
                        f"{CLAP_MIN_WINDOW:.1f}s e {CLAP_MAX_WINDOW:.1f}s...",
                        flush=True,
                    )
                time.sleep(0.02)
    except Exception as exc:
        logging.error("Erro no stream de audio: %s", exc)
        if not silent:
            print(f"ERRO no stream de audio: {exc}")
            print(f"Consulte: {LOG_FILE}")
        return False

    if not silent:
        print(f"\nTimeout - {LISTEN_DURATION}s sem deteccao. Encerrando.")
    return False


def main() -> int:
    args = sys.argv[1:]
    background = "--background" in args
    force_cal = "--calibrar" in args
    debug = "--debug" in args

    if not check_microphone():
        if not background:
            print(f"ERRO: Microfone nao disponivel. Consulte: {LOG_FILE}")
        return 1

    if force_cal:
        profile = run_calibration()
    elif PROFILE_FILE.exists():
        profile = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
        if int(profile.get("profile_version", 0)) < PROFILE_VERSION:
            upgraded = _upgrade_profile(profile)
            if upgraded is not None:
                profile = upgraded
        if not _profile_is_valid(profile):
            message = "Perfil antigo ou inconsistente. Recalibracao necessaria."
            logging.error(message)
            if background:
                return 1
            print(message)
            profile = run_calibration()
        elif not background:
            print(f"Perfil carregado (calibrado em {profile.get('calibrated_at', '?')})")
            print(
                f"  ruido pico={profile.get('noise_peak', 0):.4f}  "
                f"rms={profile.get('noise_rms', 0):.4f}"
            )
            print(
                f"  limiar pico={profile.get('detect_peak_threshold', 0):.4f}  "
                f"rms={profile.get('detect_rms_threshold', 0):.4f}"
            )
    else:
        if background:
            logging.error("Perfil nao encontrado (%s). Execute '--calibrar' primeiro.", PROFILE_FILE)
            return 1
        profile = run_calibration()

    success = listen_for_claps(profile, silent=background, debug=debug)
    return 0 if success else 2


if __name__ == "__main__":
    sys.exit(main())
