from __future__ import annotations

import http.cookiejar
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

IS_FROZEN = getattr(sys, "frozen", False)
RESOURCE_ROOT = Path(
    getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)
).resolve()
APP_ROOT = (
    Path(sys.executable).resolve().parent
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)
PROJECT_ROOT = RESOURCE_ROOT
BIN_DIR = RESOURCE_ROOT / "bin"
ASSETS_DIR = RESOURCE_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "relay.ico"


def _resolve_writable_data_dir() -> Path:
    if not IS_FROZEN:
        return APP_ROOT / "data"
    portable_dir = APP_ROOT / "data"
    try:
        portable_dir.mkdir(parents=True, exist_ok=True)
        probe = portable_dir / ".write_test"
        probe.touch()
        probe.unlink(missing_ok=True)
        return portable_dir
    except OSError:
        local_app = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Relay" / "data"
        local_app.mkdir(parents=True, exist_ok=True)
        return local_app


DATA_DIR = _resolve_writable_data_dir()
MANAGED_COOKIES_FILE = DATA_DIR / "cookies.txt"
DEFAULT_OUTPUT_DIR = Path.home() / "Downloads" / "Relay"

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE_RE = re.compile(r"\s+")
_MULTI_UNDERSCORE_RE = re.compile(r"_{2,}")

_path_lock = threading.Lock()
_reserved_paths: set[str] = set()
_webview_window: Any = None


@dataclass(frozen=True)
class BinaryResolution:
    ffmpeg_path: Optional[str]
    ffmpeg_source: Optional[str]
    ffprobe_path: Optional[str]
    ffprobe_source: Optional[str]
    ytdlp_ffmpeg_location: Optional[str]

    @property
    def ffmpeg_ready(self) -> bool:
        return bool(self.ffmpeg_path and Path(self.ffmpeg_path).is_file())

    @property
    def ffprobe_ready(self) -> bool:
        return bool(self.ffprobe_path and Path(self.ffprobe_path).is_file())


def set_webview_window(window: Any) -> None:
    """Register the active pywebview window for native OS dialogs."""
    global _webview_window
    _webview_window = window


def get_webview_window() -> Any:
    return _webview_window


def ensure_output_dir(path: Optional[str | Path] = None) -> Path:
    """Ensure the target output directory exists and return its resolved Path."""
    if path:
        target = Path(path).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        return target.resolve()

    try:
        DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        return DEFAULT_OUTPUT_DIR.resolve()
    except OSError:
        fallback = APP_ROOT / "downloads"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback.resolve()


def _resolve_in_bin(binary_base: str) -> Optional[Path]:
    candidates = [f"{binary_base}.exe", binary_base] if sys.platform == "win32" else [binary_base]
    search_dirs = [BIN_DIR]
    app_bin = APP_ROOT / "bin"
    if app_bin.resolve() != BIN_DIR.resolve():
        search_dirs.append(app_bin)

    for folder in search_dirs:
        for name in candidates:
            candidate = folder / name
            if candidate.is_file():
                return candidate.resolve()
    return None


def resolve_ffmpeg_binaries() -> BinaryResolution:
    """
    Resolve ffmpeg and ffprobe in strict priority order:
    1. ./bin/
    2. imageio_ffmpeg.get_ffmpeg_exe()
    3. System PATH
    """
    ffmpeg_path: Optional[str] = None
    ffmpeg_source: Optional[str] = None
    ffprobe_path: Optional[str] = None
    ffprobe_source: Optional[str] = None

    local_ffmpeg = _resolve_in_bin("ffmpeg")
    if local_ffmpeg:
        ffmpeg_path = str(local_ffmpeg)
        ffmpeg_source = "local_bin"

    local_ffprobe = _resolve_in_bin("ffprobe")
    if local_ffprobe:
        ffprobe_path = str(local_ffprobe)
        ffprobe_source = "local_bin"

    if not ffmpeg_path:
        try:
            import imageio_ffmpeg

            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).is_file():
                ffmpeg_path = str(Path(exe).resolve())
                ffmpeg_source = "imageio_ffmpeg"
                if not ffprobe_path:
                    sibling_names = ["ffprobe.exe", "ffprobe"] if sys.platform == "win32" else ["ffprobe"]
                    for name in sibling_names:
                        sibling = Path(exe).resolve().parent / name
                        if sibling.is_file():
                            ffprobe_path = str(sibling)
                            ffprobe_source = "imageio_ffmpeg"
                            break
        except Exception:
            pass

    if not ffmpeg_path:
        sys_ffmpeg = shutil.which("ffmpeg")
        if sys_ffmpeg and Path(sys_ffmpeg).is_file():
            ffmpeg_path = str(Path(sys_ffmpeg).resolve())
            ffmpeg_source = "system_path"

    if not ffprobe_path:
        sys_ffprobe = shutil.which("ffprobe")
        if sys_ffprobe and Path(sys_ffprobe).is_file():
            ffprobe_path = str(Path(sys_ffprobe).resolve())
            ffprobe_source = "system_path"

    ytdlp_location: Optional[str] = None
    if ffmpeg_path:
        if ffmpeg_source == "local_bin" and ffprobe_source == "local_bin":
            ytdlp_location = str(BIN_DIR.resolve())
        else:
            ytdlp_location = ffmpeg_path

    return BinaryResolution(
        ffmpeg_path=ffmpeg_path,
        ffmpeg_source=ffmpeg_source,
        ffprobe_path=ffprobe_path,
        ffprobe_source=ffprobe_source,
        ytdlp_ffmpeg_location=ytdlp_location,
    )


def get_ytdlp_version() -> Optional[str]:
    try:
        import yt_dlp.version

        return str(yt_dlp.version.__version__)
    except Exception:
        return None


def _count_netscape_cookies(text: str) -> int:
    count = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in stripped:
            count += 1
    return count


def save_uploaded_cookies(raw_content: str | bytes) -> dict[str, Any]:
    """Validate and persist a Netscape cookies.txt file into relay-app/data/cookies.txt."""
    if isinstance(raw_content, bytes):
        text = raw_content.decode("utf-8", errors="replace")
    else:
        text = str(raw_content)

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError("Uploaded cookies.txt file is empty.")

    cookie_count = _count_netscape_cookies(normalized)
    if cookie_count == 0 and "HTTP Cookie File" not in normalized:
        raise ValueError(
            "Invalid cookies.txt format. Export cookies in Netscape format (tab-separated lines)."
        )

    if not normalized.startswith("#"):
        normalized = "# Netscape HTTP Cookie File\n" + normalized

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MANAGED_COOKIES_FILE.write_text(normalized + "\n", encoding="utf-8")
    return get_managed_cookies_status()


def get_managed_cookies_status() -> dict[str, Any]:
    if not MANAGED_COOKIES_FILE.is_file():
        return {
            "exists": False,
            "path": str(MANAGED_COOKIES_FILE.resolve()),
            "size_bytes": 0,
            "cookie_count": 0,
            "updated_at": None,
        }
    stat = MANAGED_COOKIES_FILE.stat()
    try:
        content = MANAGED_COOKIES_FILE.read_text(encoding="utf-8", errors="replace")
        count = _count_netscape_cookies(content)
    except OSError:
        count = 0

    return {
        "exists": True,
        "path": str(MANAGED_COOKIES_FILE.resolve()),
        "size_bytes": int(stat.st_size),
        "cookie_count": count,
        "updated_at": float(stat.st_mtime),
    }


def clear_managed_cookies() -> bool:
    if MANAGED_COOKIES_FILE.is_file():
        MANAGED_COOKIES_FILE.unlink(missing_ok=True)
        return True
    return False


def resolve_cookie_file_path(explicit_path: Optional[str] = None) -> Optional[Path]:
    """Find the active cookies.txt file across explicit path, data/cookies.txt, and ./cookies.txt."""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path).expanduser())
    candidates.append(MANAGED_COOKIES_FILE)
    if not IS_FROZEN:
        candidates.append(PROJECT_ROOT / "cookies.txt")
    else:
        candidates.append(APP_ROOT / "cookies.txt")

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _export_browser_cookies_via_bc3(browser_name: str) -> Optional[Path]:
    """
    Use browser_cookie3 (which handles Windows locked SQLite DBs via shadowcopy/temp copy)
    and export cookies to a temporary Netscape MozillaCookieJar file for yt-dlp.
    """
    try:
        import browser_cookie3
    except ImportError:
        return None

    loader_map = {
        "edge": getattr(browser_cookie3, "edge", None),
        "chrome": getattr(browser_cookie3, "chrome", None),
        "brave": getattr(browser_cookie3, "brave", None),
        "firefox": getattr(browser_cookie3, "firefox", None),
    }
    loader = loader_map.get(browser_name.lower())
    if loader is None:
        return None

    try:
        cj = loader()
    except Exception:
        return None

    cookies = list(cj)
    if not cookies:
        return None

    fd, tmp_name = tempfile.mkstemp(prefix=f"relay_{browser_name}_", suffix=".txt")
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        moz_jar = http.cookiejar.MozillaCookieJar(str(tmp_path))
        for cookie in cookies:
            moz_jar.set_cookie(cookie)
        moz_jar.save(ignore_discard=True, ignore_expires=True)
        if tmp_path.is_file() and tmp_path.stat().st_size > 0:
            return tmp_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        return None

    tmp_path.unlink(missing_ok=True)
    return None


def prepare_cookie_opts(
    cookie_source: Optional[str],
    cookie_file: Optional[str] = None,
) -> tuple[dict[str, Any], Optional[Path]]:
    """
    Prepare yt-dlp cookie options safely.
    Returns (ydl_cookie_opts, temp_cookie_path_to_cleanup).
    """
    source = (cookie_source or "none").strip().lower()
    if source in ("", "none"):
        return {}, None

    if source == "cookies.txt":
        resolved = resolve_cookie_file_path(cookie_file)
        if not resolved:
            raise ValueError(
                "No cookies.txt loaded. Drag & drop a cookies.txt file onto Relay or click Choose .txt."
            )
        return {"cookiefile": str(resolved)}, None

    if source in ("edge", "chrome", "brave", "firefox"):
        # Tier 1: Export via browser_cookie3 (bypasses locked Chromium cookie DB on Windows)
        temp_jar = _export_browser_cookies_via_bc3(source)
        if temp_jar is not None:
            return {"cookiefile": str(temp_jar)}, temp_jar

        # Tier 2: Fallback to yt-dlp's native cookiesfrombrowser
        return {"cookiesfrombrowser": (source,)}, None

    return {}, None


def cleanup_temp_cookie_file(temp_path: Optional[Path]) -> None:
    if temp_path:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def get_lan_ipv4() -> str:
    """Detect the PC's active LAN or Mobile Hotspot IPv4 address with 127.0.0.1 fallback."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.5)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        hostname_ip = socket.gethostbyname(socket.gethostname())
        if hostname_ip and not hostname_ip.startswith("127."):
            return hostname_ip
    except OSError:
        pass

    return "127.0.0.1"


def get_engine_health(current_output_dir: Path) -> dict[str, Any]:
    bins = resolve_ffmpeg_binaries()
    return {
        "status": "ok",
        "ffmpeg_ready": bins.ffmpeg_ready,
        "ffmpeg_path": bins.ffmpeg_path,
        "ffmpeg_source": bins.ffmpeg_source,
        "ffprobe_ready": bins.ffprobe_ready,
        "ffprobe_path": bins.ffprobe_path,
        "ffprobe_source": bins.ffprobe_source,
        "yt_dlp_version": get_ytdlp_version(),
        "default_output_dir": str(DEFAULT_OUTPUT_DIR.resolve()),
        "output_dir": str(current_output_dir.resolve()),
        "managed_cookies": get_managed_cookies_status(),
        "platform": sys.platform,
    }


def sanitize_filename(name: str, max_length: int = 160) -> str:
    """Sanitize a media title into a safe Windows/cross-platform filename stem."""
    if not name:
        return "relay_media"

    cleaned = name.replace(":", " - ")
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", cleaned)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" ._")

    if not cleaned:
        cleaned = "relay_media"

    stem_head = cleaned.split(".")[0].upper()
    if stem_head in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" ._")

    return cleaned or "relay_media"


def reserve_unique_filepath(directory: Path, stem: str, ext: str) -> Path:
    """
    Reserve a collision-free output path (`name.mp4`, `name (1).mp4`, ...).
    Caller should call `release_reserved_path()` once finalized or aborted.
    """
    ensure_output_dir(directory)
    safe_stem = sanitize_filename(stem)
    clean_ext = ext if ext.startswith(".") else f".{ext}"

    with _path_lock:
        index = 0
        while True:
            suffix = "" if index == 0 else f" ({index})"
            candidate = (directory / f"{safe_stem}{suffix}{clean_ext}").resolve()
            key = str(candidate).lower()
            temp_part = Path(f"{candidate}.part")
            if not candidate.exists() and not temp_part.exists() and key not in _reserved_paths:
                _reserved_paths.add(key)
                return candidate
            index += 1


def release_reserved_path(path: Optional[Path | str]) -> None:
    if not path:
        return
    key = str(Path(path).resolve()).lower()
    with _path_lock:
        _reserved_paths.discard(key)


def pick_folder_native(initial_dir: Optional[str] = None) -> Optional[str]:
    """Open a native OS folder picker dialog using pywebview or Windows fallback."""
    start_dir = str(ensure_output_dir(initial_dir)) if initial_dir else str(ensure_output_dir())

    win = get_webview_window()
    if win is not None:
        try:
            import webview

            folder_dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
            if folder_dialog is None:
                folder_dialog = getattr(webview, "FOLDER_DIALOG", 20)
            result = win.create_file_dialog(folder_dialog, directory=start_dir)
            if result and len(result) > 0:
                chosen = Path(result[0]).resolve()
                chosen.mkdir(parents=True, exist_ok=True)
                return str(chosen)
            return None
        except Exception:
            pass

    if sys.platform == "win32":
        escaped = start_dir.replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description = 'Select Relay Download Folder'; "
            f"$d.SelectedPath = '{escaped}'; "
            "$d.ShowNewFolderButton = $true; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            chosen_raw = proc.stdout.strip()
            if chosen_raw:
                chosen = Path(chosen_raw).resolve()
                chosen.mkdir(parents=True, exist_ok=True)
                return str(chosen)
            return None
        except Exception:
            pass

    return None


def pick_cookies_file_native(initial_dir: Optional[str] = None) -> Optional[str]:
    """Open a native OS file picker for cookies.txt."""
    start_dir = str(Path(initial_dir).expanduser()) if initial_dir else str(Path.home())

    win = get_webview_window()
    if win is not None:
        try:
            import webview

            open_dialog = getattr(getattr(webview, "FileDialog", None), "OPEN", None)
            if open_dialog is None:
                open_dialog = getattr(webview, "OPEN_DIALOG", 10)
            result = win.create_file_dialog(
                open_dialog,
                directory=start_dir,
                allow_multiple=False,
                file_types=("Cookie files (*.txt)", "All files (*.*)"),
            )
            if result and len(result) > 0:
                chosen = Path(result[0]).resolve()
                if chosen.is_file():
                    return str(chosen)
            return None
        except Exception:
            pass

    if sys.platform == "win32":
        escaped = start_dir.replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            "$d.Title = 'Select cookies.txt'; "
            f"$d.InitialDirectory = '{escaped}'; "
            "$d.Filter = 'Cookie files (*.txt)|*.txt|All files (*.*)|*.*'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            chosen_raw = proc.stdout.strip()
            if chosen_raw and Path(chosen_raw).is_file():
                return str(Path(chosen_raw).resolve())
            return None
        except Exception:
            pass

    return None


def open_file_in_os(filepath: str) -> None:
    """Open a downloaded media file with the system's default application."""
    target = Path(filepath).resolve()
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")

    if sys.platform == "win32":
        os.startfile(str(target))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def reveal_file_in_explorer(filepath: str) -> None:
    """Reveal a downloaded file in Windows Explorer (or system file manager)."""
    target = Path(filepath).resolve()
    if not target.exists():
        if target.parent.exists():
            target = target.parent
        else:
            raise FileNotFoundError(f"Path not found: {target}")

    if sys.platform == "win32":
        if target.is_file():
            subprocess.Popen(["explorer", f"/select,{os.path.normpath(str(target))}"])
        else:
            subprocess.Popen(["explorer", os.path.normpath(str(target))])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(target)])
    else:
        folder = target if target.is_dir() else target.parent
        subprocess.Popen(["xdg-open", str(folder)])
