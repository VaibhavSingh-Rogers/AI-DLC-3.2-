"""Launch the packaged local application and open it in the default browser."""
from __future__ import annotations

import argparse
import multiprocessing
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser


def bundle_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))


def initialize_config(data_dir: Path, example: Path) -> bool:
    """Create a private per-user configuration once without replacing existing settings."""
    data_dir.mkdir(parents=True, exist_ok=True)
    config = data_dir / ".env"
    if config.exists():
        return False
    content = example.read_text(encoding="utf-8")
    token = secrets.token_urlsafe(28)
    content, count = re.subn(r"^API_TOKEN=.*$", f"API_TOKEN={token}", content, count=1, flags=re.MULTILINE)
    if count != 1:
        raise ValueError("The bundled configuration template is missing API_TOKEN.")
    try:
        with config.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    except FileExistsError:
        return False
    return True


def open_when_ready(server, url: str) -> None:
    while not server.started and not server.should_exit:
        time.sleep(0.1)
    if server.started and not webbrowser.open(url):
        print(f"Could not open a browser automatically. Open {url}", flush=True)


def configure_runtime_cache(data_dir: Path) -> None:
    from dotenv import load_dotenv

    load_dotenv(data_dir / ".env", override=False)
    if not os.environ.get("COPILOT_CLI_EXTRACT_DIR"):
        os.environ["COPILOT_CLI_EXTRACT_DIR"] = str(data_dir / "copilot-runtime")


def main() -> None:
    import msvcrt

    parser = argparse.ArgumentParser(description="Run AI DLC locally.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically.")
    args = parser.parse_args()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is not set; a per-user data directory is required.")
    data_dir = Path(local_app_data) / "AI-DLC"
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "application.lock").open("a+b") as lock:
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("AI DLC is already running. Close its console window before starting another instance.") from exc

        root = bundle_root()
        frontend = root / "frontend" / "browser"
        if not (frontend / "index.html").is_file():
            raise RuntimeError(f"The packaged frontend is missing from {frontend}.")
        first_run = initialize_config(data_dir, root / ".env.example")
        os.chdir(data_dir)
        configure_runtime_cache(data_dir)

        import uvicorn
        from fastapi.staticfiles import StaticFiles
        from app.main import app, settings

        if not settings.api_token:
            raise RuntimeError(f"API_TOKEN must be set in {data_dir / '.env'}.")
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            print(f"\nAI DLC: {url}\nUser data: {data_dir}")
            if first_run:
                print(f"First-run login token: {settings.api_token}")
                print("Save this token securely. It is also stored in your local .env file.")
            else:
                print(f"Your login token is in {data_dir / '.env'} (API_TOKEN).")
            print("Keep this window open while using AI DLC. Press Ctrl+C to stop.\n", flush=True)
            server = uvicorn.Server(uvicorn.Config(app, log_level="info"))
            if not args.no_browser:
                threading.Thread(target=open_when_ready, args=(server, url), daemon=True).start()
            server.run(sockets=[listener])


if __name__ == "__main__":
    multiprocessing.freeze_support()
    try:
        main()
    except Exception as exc:
        print(f"\nAI DLC could not start: {exc}", file=sys.stderr, flush=True)
        if sys.stdin and sys.stdin.isatty():
            input("Press Enter to close.")
        raise SystemExit(1) from exc
