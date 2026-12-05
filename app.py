from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

# In --noconsole PyInstaller builds on Windows, sys.stdout/stderr may be None.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# Mandatory Windows Asyncio Safety: enforce Proactor loop before Uvicorn/FastAPI starts
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.downloader import RelayDownloader
from core.system import (
    ICON_PATH,
    RESOURCE_ROOT,
    clear_managed_cookies,
    get_engine_health,
    get_lan_ipv4,
    get_managed_cookies_status,
    open_file_in_os,
    pick_cookies_file_native,
    pick_folder_native,
    reveal_file_in_explorer,
    save_uploaded_cookies,
    set_webview_window,
)

BASE_DIR = RESOURCE_ROOT
UI_DIR = BASE_DIR / "ui"

downloader = RelayDownloader(max_concurrent_downloads=3)
_active_port: Optional[int] = None

app = FastAPI(title="Relay", version="1.1.0")
app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")


class InspectRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    cookie_source: Optional[str] = "none"
    cookie_file: Optional[str] = None


class DownloadRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    mode: str = "video"
    quality: str = "1080"
    title: Optional[str] = None
    thumbnail: Optional[str] = None
    cookie_source: Optional[str] = "none"
    cookie_file: Optional[str] = None
    output_dir: Optional[str] = None
    spotify_meta: Optional[dict[str, Any]] = None


class BatchDownloadRequest(BaseModel):
    tracks: list[dict[str, Any]] = Field(..., min_length=1)
    quality: str = "mp3_320"
    cookie_source: Optional[str] = "none"
    cookie_file: Optional[str] = None
    output_dir: Optional[str] = None


class FileActionRequest(BaseModel):
    filepath: Optional[str] = None
    task_id: Optional[str] = None


class OutputDirRequest(BaseModel):
    output_dir: str = Field(..., min_length=1)


class UploadCookiesRequest(BaseModel):
    content: str = Field(..., min_length=1)
    filename: Optional[str] = "cookies.txt"


def _validate_http_url(url: str) -> str:
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Please enter a valid http:// or https:// media URL.")
    return cleaned


def _resolve_action_filepath(payload: FileActionRequest) -> str:
    if payload.task_id:
        task = downloader.get_task(payload.task_id)
        if task and task.filepath:
            return task.filepath
    if payload.filepath:
        return payload.filepath
    raise HTTPException(status_code=400, detail="No valid file path provided.")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(
        str(UI_DIR / "index.html"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/manifest.json", include_in_schema=False)
async def serve_manifest() -> FileResponse:
    return FileResponse(
        str(UI_DIR / "manifest.json"),
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon() -> FileResponse:
    if ICON_PATH.is_file():
        return FileResponse(str(ICON_PATH), media_type="image/x-icon")
    raise HTTPException(status_code=404, detail="Icon not found.")


@app.get("/api/health")
async def api_health() -> JSONResponse:
    return JSONResponse(get_engine_health(downloader.output_dir))


@app.get("/api/network-info")
async def api_network_info(request: Request) -> JSONResponse:
    ip = get_lan_ipv4()
    port = _active_port or request.url.port or 8000
    return JSONResponse({"url": f"http://{ip}:{port}", "ip": ip, "port": port})


@app.get("/api/fetch-file/{task_id}")
async def api_fetch_file(task_id: str) -> FileResponse:
    task = downloader.get_task(task_id)
    if not task or task.status != "completed" or not task.filepath:
        raise HTTPException(status_code=404, detail="Completed file not available for this task.")
    target = Path(task.filepath).resolve()
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File no longer exists on disk.")
    return FileResponse(
        path=str(target),
        filename=target.name,
        media_type="application/octet-stream",
        content_disposition_type="attachment",
    )


@app.post("/api/info")
async def api_info(body: InspectRequest) -> JSONResponse:
    clean_url = _validate_http_url(body.url)
    try:
        info = await downloader.inspect_url(
            url=clean_url,
            cookie_source=body.cookie_source,
            cookie_file=body.cookie_file,
        )
        return JSONResponse(info)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/download")
async def api_download(body: DownloadRequest) -> JSONResponse:
    clean_url = _validate_http_url(body.url)
    try:
        task = downloader.enqueue_download(
            url=clean_url,
            mode=body.mode,
            quality=body.quality,
            title=body.title,
            thumbnail=body.thumbnail,
            cookie_source=body.cookie_source,
            cookie_file=body.cookie_file,
            output_dir=body.output_dir,
            spotify_meta=body.spotify_meta,
        )
        return JSONResponse(task.to_payload())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/download-batch")
async def api_download_batch(body: BatchDownloadRequest) -> JSONResponse:
    try:
        tasks = downloader.enqueue_batch(
            tracks=body.tracks,
            quality=body.quality,
            cookie_source=body.cookie_source,
            cookie_file=body.cookie_file,
            output_dir=body.output_dir,
        )
        return JSONResponse({"tasks": [t.to_payload() for t in tasks]})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/tasks")
async def api_tasks() -> JSONResponse:
    return JSONResponse({"tasks": downloader.list_tasks()})


@app.delete("/api/tasks/{task_id}")
async def api_delete_task(task_id: str) -> JSONResponse:
    removed = downloader.remove_task(task_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Task not found or still active.")
    return JSONResponse({"removed": True, "task_id": task_id})


@app.post("/api/cancel/{task_id}")
async def api_cancel(task_id: str) -> JSONResponse:
    task = downloader.cancel_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Download task not found.")
    return JSONResponse(task.to_payload())


@app.get("/api/progress/{task_id}")
async def api_progress(task_id: str, request: Request) -> StreamingResponse:
    task = downloader.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Download task not found.")

    loop = asyncio.get_running_loop()
    queue = task.subscribe(loop)

    async def event_stream():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=10.0)
                    yield f"data: {json.dumps(payload)}\n\n"
                    if payload.get("status") in ("completed", "failed", "cancelled"):
                        break
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    if task.is_terminal():
                        yield f"data: {json.dumps(task.to_payload())}\n\n"
                        break
        finally:
            task.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/select-folder")
async def api_select_folder() -> JSONResponse:
    chosen = await asyncio.to_thread(pick_folder_native, str(downloader.output_dir))
    if chosen:
        updated = downloader.set_output_dir(chosen)
        return JSONResponse({"selected": True, "output_dir": str(updated)})
    return JSONResponse({"selected": False, "output_dir": str(downloader.output_dir)})


@app.post("/api/output-dir")
async def api_set_output_dir(body: OutputDirRequest) -> JSONResponse:
    try:
        updated = downloader.set_output_dir(body.output_dir)
        return JSONResponse({"output_dir": str(updated)})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid directory: {exc}") from exc


@app.post("/api/select-cookies-file")
async def api_select_cookies_file() -> JSONResponse:
    chosen = await asyncio.to_thread(pick_cookies_file_native, str(BASE_DIR))
    if not chosen:
        return JSONResponse({"selected": False, "cookie_file": None, "managed_cookies": get_managed_cookies_status()})
    try:
        raw = Path(chosen).read_text(encoding="utf-8", errors="replace")
        status = save_uploaded_cookies(raw)
        return JSONResponse({"selected": True, "cookie_file": status["path"], "managed_cookies": status})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/upload-cookies")
async def api_upload_cookies(body: UploadCookiesRequest) -> JSONResponse:
    try:
        status = save_uploaded_cookies(body.content)
        return JSONResponse({"ok": True, **status})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/cookies")
async def api_clear_cookies() -> JSONResponse:
    cleared = clear_managed_cookies()
    return JSONResponse({"cleared": cleared, "managed_cookies": get_managed_cookies_status()})


@app.post("/api/open-file")
async def api_open_file(body: FileActionRequest) -> JSONResponse:
    filepath = _resolve_action_filepath(body)
    try:
        await asyncio.to_thread(open_file_in_os, filepath)
        return JSONResponse({"ok": True, "filepath": filepath})
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/reveal-file")
async def api_reveal_file(body: FileActionRequest) -> JSONResponse:
    filepath = _resolve_action_filepath(body)
    try:
        await asyncio.to_thread(reveal_file_in_explorer, filepath)
        return JSONResponse({"ok": True, "filepath": filepath})
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/thumbnail", include_in_schema=False)
async def api_thumbnail(url: str = Query(..., min_length=4, max_length=2048)) -> Response:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Invalid thumbnail URL.")

    def _fetch() -> tuple[bytes, str]:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            ctype = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
            if not ctype.startswith("image/"):
                raise ValueError("Not an image response")
            data = resp.read(5 * 1024 * 1024 + 1)
            if len(data) > 5 * 1024 * 1024:
                raise ValueError("Thumbnail too large")
            return data, ctype

    try:
        data, content_type = await asyncio.to_thread(_fetch)
        return Response(
            content=data,
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=3600"},
        )
    except Exception:
        raise HTTPException(status_code=404, detail="Thumbnail unavailable.")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("0.0.0.0", 0))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(sock.getsockname()[1])


def _wait_for_server(host: str, port: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((probe_host, port), timeout=0.25):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def launch_desktop(host: str = "0.0.0.0", port: Optional[int] = None, headless: bool = False) -> None:
    global _active_port
    target_port = port or _find_free_port()
    _active_port = target_port
    is_frozen = getattr(sys, "frozen", False)
    config = uvicorn.Config(
        app,
        host=host,
        port=target_port,
        log_level="warning",
        log_config=None if is_frozen else uvicorn.config.LOGGING_CONFIG,
        access_log=False,
        loop="asyncio",
    )
    server = uvicorn.Server(config)
    server_thread = threading.Thread(
        target=server.run,
        name="relay-uvicorn",
        daemon=True,
    )
    server_thread.start()

    if not _wait_for_server(host, target_port, timeout=12.0):
        downloader.shutdown()
        raise RuntimeError("Failed to start Relay local server.")

    local_url = f"http://127.0.0.1:{target_port}"

    if headless:
        lan_ip = get_lan_ipv4()
        print(f"Relay server running in headless mode at {local_url} (LAN: http://{lan_ip}:{target_port})")
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            downloader.shutdown()
            server.should_exit = True
            server_thread.join(timeout=2.0)
        return

    import webview

    window = webview.create_window(
        title="Relay",
        url=local_url,
        width=1120,
        height=760,
        min_size=(900, 640),
        background_color="#09090B",
        text_select=True,
    )
    set_webview_window(window)

    def _on_closed() -> None:
        set_webview_window(None)
        downloader.shutdown()
        server.should_exit = True

    window.events.closed += _on_closed

    try:
        webview.start(
            debug=False,
            icon=str(ICON_PATH) if ICON_PATH.is_file() else None,
        )
    finally:
        _on_closed()
        server_thread.join(timeout=2.0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Relay Desktop Media Downloader")
    parser.add_argument("--headless", action="store_true", help="Run FastAPI server without pywebview GUI")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: free random port)")
    args = parser.parse_args()
    launch_desktop(port=args.port, headless=args.headless)
