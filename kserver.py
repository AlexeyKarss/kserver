#!/usr/bin/env python3
"""A tiny file server with uploads and a paste box.

Run it from the directory you want to share:

    python kserver.py

Then open http://localhost:8000/
"""

from __future__ import annotations

import argparse
from email.parser import BytesParser
from email.policy import default
import html
import json
import os
import posixpath
import re
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


DEFAULT_PORT = 8000
MAX_UPLOAD_SIZE = 1024 * 1024 * 1024
MAX_CHAT_MESSAGES = 200


def safe_join(root: Path, requested: str) -> Path | None:
    """Resolve a URL path inside root, or return None for traversal attempts."""
    requested = urllib.parse.unquote(requested.split("?", 1)[0].split("#", 1)[0])
    requested = posixpath.normpath(requested)
    parts = [part for part in requested.split("/") if part and part not in (".", "..")]
    target = root.joinpath(*parts).resolve()

    try:
        target.relative_to(root)
    except ValueError:
        return None

    return target


def unique_path(path: Path) -> Path:
    """Return path, or a numbered sibling if it already exists."""
    if not path.exists():
        return path

    stem = path.stem
    suffix = path.suffix
    parent = path.parent

    for number in range(1, 10_000):
        candidate = parent / f"{stem} ({number}){suffix}"
        if not candidate.exists():
            return candidate

    raise OSError(f"Could not find a free filename for {path.name!r}")


def sanitize_filename(raw_name: str, fallback: str = "upload.bin") -> str:
    name = Path(raw_name.replace("\\", "/")).name.strip()
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name)
    return name or fallback


class KServerHandler(SimpleHTTPRequestHandler):
    server_version = "KServer/0.1"
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".csv": "text/csv; charset=utf-8",
        ".log": "text/plain; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }

    def __init__(self, *args, directory: str | None = None, **kwargs):
        self.root = Path(directory or os.getcwd()).resolve()
        super().__init__(*args, directory=str(self.root), **kwargs)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == "/":
            message = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("message", [""])[0]
            self.send_home(message)
            return

        if parsed.path == "/chat":
            self.send_chat()
            return

        if parsed.path == "/__chat_messages__":
            self.send_chat_messages()
            return

        super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == "/__upload__":
            self.handle_upload()
            return

        if parsed.path == "/__paste__":
            self.handle_paste()
            return

        if parsed.path == "/__chat__":
            self.handle_chat()
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown action")

    def page_head(self, title: str) -> str:
        return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{
      color-scheme: light dark;
      font-family: Inter, Segoe UI, system-ui, sans-serif;
      background: #f5f5f0;
      color: #20201d;
    }}
    body {{
      margin: 0;
      min-height: 100vh;
      background: linear-gradient(180deg, #fbfbf7 0%, #eceee6 100%);
    }}
    main {{
      width: min(980px, calc(100% - 32px));
      margin: 0 auto;
      padding: 32px 0 48px;
    }}
    header {{
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: end;
      margin-bottom: 24px;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(32px, 5vw, 54px);
      line-height: 1;
      letter-spacing: 0;
    }}
    nav {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }}
    nav a {{
      border: 1px solid #bfc4b4;
      border-radius: 6px;
      padding: 8px 12px;
      background: rgba(255, 255, 255, 0.55);
      color: #135d75;
      font-weight: 650;
      text-decoration: none;
    }}
    nav a:hover {{
      background: #fff;
      text-decoration: none;
    }}
    .message {{
      margin: 0 0 18px;
      padding: 10px 12px;
      border-left: 4px solid #2f855a;
      background: #e8f4ee;
      color: #173c2b;
    }}
    section {{
      margin-top: 22px;
      padding-top: 22px;
      border-top: 1px solid #d8dbd0;
    }}
    h2 {{
      font-size: 18px;
      margin: 0 0 12px;
    }}
    form {{
      display: grid;
      gap: 12px;
    }}
    .inline {{
      grid-template-columns: 1fr auto;
      align-items: center;
    }}
    input[type="file"], input[type="text"], textarea {{
      width: 100%;
      box-sizing: border-box;
      border: 1px solid #bfc4b4;
      border-radius: 6px;
      padding: 10px 12px;
      background: #fff;
      color: #20201d;
      font: inherit;
    }}
    textarea {{
      min-height: 180px;
      resize: vertical;
      line-height: 1.45;
    }}
    button {{
      border: 0;
      border-radius: 6px;
      padding: 10px 14px;
      background: #1f6f8b;
      color: white;
      font: inherit;
      font-weight: 650;
      cursor: pointer;
    }}
    button:hover {{
      background: #18566c;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      background: rgba(255, 255, 255, 0.55);
    }}
    th, td {{
      text-align: left;
      padding: 10px 8px;
      border-bottom: 1px solid #dfe2d7;
    }}
    th {{
      color: #55594d;
      font-size: 13px;
      text-transform: uppercase;
    }}
    a {{
      color: #135d75;
      font-weight: 650;
      text-decoration: none;
      overflow-wrap: anywhere;
    }}
    a:hover {{
      text-decoration: underline;
    }}
    .empty, .meta {{
      color: #66695e;
    }}
    .chat-log {{
      height: min(58vh, 520px);
      min-height: 280px;
      overflow-y: auto;
      border: 1px solid #d8dbd0;
      border-radius: 6px;
      background: rgba(255, 255, 255, 0.55);
      padding: 12px;
    }}
    .chat-entry {{
      padding: 10px 0;
      border-bottom: 1px solid #e2e4dc;
    }}
    .chat-entry:last-child {{
      border-bottom: 0;
    }}
    .chat-meta {{
      color: #66695e;
      font-size: 13px;
      margin-bottom: 4px;
    }}
    .chat-text {{
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      line-height: 1.45;
    }}
    .upload-status {{
      display: none;
      gap: 8px;
      color: #55594d;
    }}
    .upload-status.is-visible {{
      display: grid;
    }}
    .progress {{
      height: 10px;
      overflow: hidden;
      border-radius: 6px;
      background: #d8dbd0;
    }}
    .progress-bar {{
      width: 0%;
      height: 100%;
      background: #2f855a;
      transition: width 120ms linear;
    }}
    @media (max-width: 640px) {{
      header, .inline {{
        display: grid;
      }}
      nav {{
        justify-content: flex-start;
      }}
      th:nth-child(2), td:nth-child(2) {{
        display: none;
      }}
    }}
  </style>
</head>"""

    def send_html(self, body: str) -> None:
        encoded = body.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def send_home(self, message: str = "") -> None:
        files = sorted(
            (path for path in self.root.iterdir() if path.name != ".git"),
            key=lambda path: (not path.is_dir(), path.name.lower()),
        )
        rows = "\n".join(self.file_row(path) for path in files) or (
            '<tr><td class="empty" colspan="3">В этой папке пока нет файлов.</td></tr>'
        )

        body = f"""{self.page_head("KServer")}
<body>
  <main>
    <header>
      <h1>KServer</h1>
      <nav>
        <a href="/">Файлы</a>
        <a href="/chat">Чат</a>
      </nav>
    </header>
    {f'<p class="message">{html.escape(message)}</p>' if message else ''}

    <section>
      <h2>Файлы</h2>
      <table>
        <thead><tr><th>Имя</th><th>Размер</th><th>Изменен</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </section>

    <section>
      <h2>Загрузить файл</h2>
      <form class="inline" id="upload-form" action="/__upload__" method="post" enctype="multipart/form-data">
        <input type="file" name="file" multiple required>
        <button type="submit" id="upload-button">Загрузить</button>
      </form>
      <div class="upload-status" id="upload-status" aria-live="polite">
        <div class="progress"><div class="progress-bar" id="upload-progress"></div></div>
        <div id="upload-text">Ожидание файла</div>
      </div>
    </section>

    <section>
      <h2>Текст</h2>
      <form action="/__paste__" method="post">
        <textarea name="text" placeholder="Вставьте сюда текст"></textarea>
        <div class="inline">
          <input type="text" name="filename" value="paste.txt" aria-label="Имя файла">
          <button type="submit">Сохранить</button>
        </div>
      </form>
    </section>
  </main>
  <script>
    const uploadForm = document.querySelector("#upload-form");
    const uploadButton = document.querySelector("#upload-button");
    const uploadStatus = document.querySelector("#upload-status");
    const uploadProgress = document.querySelector("#upload-progress");
    const uploadText = document.querySelector("#upload-text");

    uploadForm.addEventListener("submit", (event) => {{
      event.preventDefault();
      const files = uploadForm.querySelector('input[type="file"]').files;
      if (!files.length) {{
        return;
      }}

      const request = new XMLHttpRequest();
      uploadStatus.classList.add("is-visible");
      uploadProgress.style.width = "0%";
      uploadText.textContent = "Загрузка началась";
      uploadButton.disabled = true;

      request.upload.addEventListener("progress", (progressEvent) => {{
        if (!progressEvent.lengthComputable) {{
          uploadText.textContent = "Загрузка идет";
          return;
        }}
        const percent = Math.round((progressEvent.loaded / progressEvent.total) * 100);
        uploadProgress.style.width = `${{percent}}%`;
        uploadText.textContent = `Загружено ${{percent}}%`;
      }});

      request.addEventListener("load", () => {{
        uploadButton.disabled = false;
        if (request.status >= 200 && request.status < 300) {{
          uploadProgress.style.width = "100%";
          uploadText.textContent = "Загрузка завершена";
          setTimeout(() => window.location.reload(), 650);
          return;
        }}
        uploadText.textContent = "Ошибка загрузки";
      }});

      request.addEventListener("error", () => {{
        uploadButton.disabled = false;
        uploadText.textContent = "Ошибка сети при загрузке";
      }});

      request.open("POST", "/__upload__");
      request.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      request.send(new FormData(uploadForm));
    }});
  </script>
</body>
</html>"""
        self.send_html(body)

    def send_chat(self) -> None:
        body = f"""{self.page_head("KServer Chat")}
<body>
  <main>
    <header>
      <h1>Чат</h1>
      <nav>
        <a href="/">Файлы</a>
        <a href="/chat">Чат</a>
      </nav>
    </header>

    <section>
      <div class="chat-log" id="chat-log">
        <div class="empty">Сообщений пока нет.</div>
      </div>
    </section>

    <section>
      <form id="chat-form">
        <textarea name="text" id="chat-text" placeholder="Сообщение" maxlength="4000" required></textarea>
        <button type="submit">Отправить</button>
      </form>
    </section>
  </main>
  <script>
    const log = document.querySelector("#chat-log");
    const form = document.querySelector("#chat-form");
    const textInput = document.querySelector("#chat-text");

    function render(messages) {{
      if (!messages.length) {{
        log.innerHTML = '<div class="empty">Сообщений пока нет.</div>';
        return;
      }}

      const wasNearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
      log.replaceChildren(...messages.map((message) => {{
        const entry = document.createElement("div");
        entry.className = "chat-entry";

        const meta = document.createElement("div");
        meta.className = "chat-meta";
        meta.textContent = message.time;

        const text = document.createElement("div");
        text.className = "chat-text";
        text.textContent = message.text;

        entry.append(meta, text);
        return entry;
      }}));

      if (wasNearBottom) {{
        log.scrollTop = log.scrollHeight;
      }}
    }}

    async function loadMessages() {{
      const response = await fetch("/__chat_messages__", {{ cache: "no-store" }});
      if (response.ok) {{
        render(await response.json());
      }}
    }}

    form.addEventListener("submit", async (event) => {{
      event.preventDefault();
      const text = textInput.value.trim();
      if (!text) {{
        return;
      }}

      const body = new URLSearchParams(new FormData(form));
      const response = await fetch("/__chat__", {{ method: "POST", body }});
      if (response.ok) {{
        textInput.value = "";
        await loadMessages();
      }}
    }});

    textInput.addEventListener("keydown", (event) => {{
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {{
        form.requestSubmit();
      }}
    }});

    loadMessages();
    setInterval(loadMessages, 1000);
  </script>
</body>
</html>"""
        self.send_html(body)

    def file_row(self, path: Path) -> str:
        display_name = path.name + ("/" if path.is_dir() else "")
        href = urllib.parse.quote(path.name)
        if path.is_dir():
            href += "/"

        stat = path.stat()
        size = "-" if path.is_dir() else self.format_size(stat.st_size)
        modified = time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime))
        return (
            "<tr>"
            f'<td><a href="{href}">{html.escape(display_name)}</a></td>'
            f'<td class="meta">{html.escape(size)}</td>'
            f'<td class="meta">{html.escape(modified)}</td>'
            "</tr>"
        )

    @staticmethod
    def format_size(size: int) -> str:
        value = float(size)
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.1f} {unit}" if unit != "B" else f"{size} B"
            value /= 1024
        return f"{size} B"

    def handle_paste(self) -> None:
        length = self.read_content_length()
        if length is None:
            return

        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = urllib.parse.parse_qs(raw, keep_blank_values=True)
        text = form.get("text", [""])[0]
        filename = sanitize_filename(form.get("filename", ["paste.txt"])[0], "paste.txt")
        if not Path(filename).suffix:
            filename += ".txt"

        target = unique_path(self.root / filename)
        target.write_text(text, encoding="utf-8")
        self.redirect_home(f"Текст сохранен в {target.name}")

    def handle_chat(self) -> None:
        length = self.read_content_length()
        if length is None:
            return

        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = urllib.parse.parse_qs(raw, keep_blank_values=True)
        text = form.get("text", [""])[0].strip()[:4000]

        if not text:
            self.send_error(HTTPStatus.BAD_REQUEST, "Message is empty")
            return

        message = {
            "text": text,
            "time": time.strftime("%H:%M:%S", time.localtime()),
        }
        with self.server.chat_lock:
            self.server.chat_messages.append(message)
            del self.server.chat_messages[:-MAX_CHAT_MESSAGES]

        encoded = b'{"ok":true}'
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def send_chat_messages(self) -> None:
        with self.server.chat_lock:
            payload = list(self.server.chat_messages)

        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def handle_upload(self) -> None:
        length = self.read_content_length()
        if length is None:
            return

        content_type = self.headers.get("Content-Type", "")
        boundary_match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type)
        if not boundary_match:
            self.send_error(HTTPStatus.BAD_REQUEST, "Missing multipart boundary")
            return

        boundary = boundary_match.group(1) or boundary_match.group(2)
        if not boundary:
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid multipart boundary")
            return

        body = self.rfile.read(length)
        saved = self.save_multipart_files(body, content_type)
        wants_json = self.headers.get("X-Requested-With") == "XMLHttpRequest"
        if not saved:
            if wants_json:
                self.send_json({"ok": False, "message": "Файл не выбран"}, HTTPStatus.BAD_REQUEST)
                return
            self.redirect_home("Файл не выбран")
            return

        names = ", ".join(saved[:3])
        if len(saved) > 3:
            names += f" и еще {len(saved) - 3}"
        if wants_json:
            self.send_json({"ok": True, "saved": saved, "message": f"Загружено: {names}"})
            return
        self.redirect_home(f"Загружено: {names}")

    def read_content_length(self) -> int | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
            return None

        if length > MAX_UPLOAD_SIZE:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request is too large")
            return None

        return length

    def save_multipart_files(self, body: bytes, content_type: str) -> list[str]:
        saved: list[str] = []

        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: "
            + content_type.encode("utf-8", errors="replace")
            + b"\r\nMIME-Version: 1.0\r\n\r\n"
            + body
        )

        for part in message.iter_parts():
            filename = part.get_filename()
            if filename is None:
                continue

            filename = sanitize_filename(filename)
            if not filename:
                continue

            payload = part.get_payload(decode=True)
            if payload is None:
                payload = b""

            target = unique_path(self.root / filename)
            target.write_bytes(payload)
            saved.append(target.name)

        return saved

    def send_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def redirect_home(self, message: str) -> None:
        query = urllib.parse.urlencode({"message": message})
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", f"/?{query}")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(
            "%s - - [%s] %s\n"
            % (self.client_address[0], self.log_date_time_string(), format % args)
        )

    def translate_path(self, path: str) -> str:
        target = safe_join(self.root, path)
        return str(target if target is not None else self.root)

    def list_directory(self, path: str):
        if Path(path).resolve() == self.root:
            self.send_home(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("message", [""])[0])
            return None

        return super().list_directory(path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve current directory with uploads and paste-to-file.")
    parser.add_argument("-p", "--port", type=int, default=DEFAULT_PORT, help=f"Port to listen on (default: {DEFAULT_PORT})")
    parser.add_argument("-b", "--bind", default="", help="Address to bind to (default: all interfaces)")
    parser.add_argument("-d", "--directory", default=os.getcwd(), help="Directory to serve (default: current directory)")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    directory = Path(args.directory).resolve()
    handler = lambda *handler_args, **handler_kwargs: KServerHandler(
        *handler_args,
        directory=str(directory),
        **handler_kwargs,
    )
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    server.chat_messages = []
    server.chat_lock = threading.Lock()

    host = args.bind or "0.0.0.0"
    print(f"Serving {directory}")
    print(f"Open http://{host}:{args.port}/")
    print("Press Ctrl+C to stop.")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
