"""
Optional official Gemini Notebook (formerly NotebookLM) API adapter (Public Preview).

Official References:
- REST API Docs: https://developers.google.com/notebook/docs
- Official Remote MCP Server: https://notebook.googleapis.com/mcp
- Scope: https://www.googleapis.com/auth/notebook (Personal Google accounts)

Supported Official Operations:
- CreateNotebook (`POST /v1/notebooks`)
- CreateSource for Web URL / YouTube URL / Text & Markdown (`POST /v1/{notebook}/sources`)
- UploadSource for local PDF / PPTX / DOCX / TXT / MD / CSV / Audio (`POST /upload/v1/{notebook}/sources?uploadType=multipart`)
- ListSources (`GET /v1/{notebook}/sources`)

NOTE: Asking questions / quiz generation / Audio Overviews are NOT yet supported in the
official consumer Public Preview API. We intentionally do NOT use unofficial cookie hacks;
instead we store the Notebook URL and 1-click Copy prompts in Notion Study Hub.
"""

from __future__ import annotations

import http.server
import json
import mimetypes
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from typing import Any

from scripts.core.config import DATA_DIR, REPO_ROOT, get_env

NOTEBOOK_API_BASE = "https://notebook.googleapis.com/v1"
NOTEBOOK_UPLOAD_BASE = "https://notebook.googleapis.com/upload/v1"
NOTEBOOK_MCP_URL = "https://notebook.googleapis.com/mcp"
NOTEBOOK_SCOPE = "https://www.googleapis.com/auth/notebook"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
NOTEBOOK_WEB_BASE = "https://notebook.google/notebook"

DEFAULT_TOKEN_PATH = DATA_DIR / "state" / "gemini_notebook_token.json"


def _resolve_path(raw: str, fallback: Path) -> Path:
    if not raw:
        return fallback
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (REPO_ROOT / p)


def _get_client_secret_path() -> Path | None:
    raw = get_env("GEMINI_NOTEBOOK_OAUTH_CLIENT_SECRET_PATH")
    if not raw or "xxxx" in raw.lower():
        return None
    p = _resolve_path(raw, DATA_DIR / "state" / "gemini_notebook_client_secret.json")
    return p if p.exists() else None


def _get_token_path() -> Path:
    raw = get_env("GEMINI_NOTEBOOK_TOKEN_PATH")
    return _resolve_path(raw, DEFAULT_TOKEN_PATH)


def is_gemini_notebook_configured() -> bool:
    """Return True if either a direct access token or OAuth refresh token is ready."""
    direct = get_env("GEMINI_NOTEBOOK_ACCESS_TOKEN")
    if direct and not direct.lower().startswith("xxxx"):
        return True
    token_path = _get_token_path()
    return token_path.exists()


def _load_oauth_client_config() -> dict[str, str]:
    secret_path = _get_client_secret_path()
    if not secret_path:
        raise ValueError(
            "GEMINI_NOTEBOOK_OAUTH_CLIENT_SECRET_PATH is not configured or file does not exist. "
            "Download Personal-mode Desktop OAuth JSON from Google Cloud Console."
        )
    raw = json.loads(secret_path.read_text(encoding="utf-8"))
    block = raw.get("installed") or raw.get("web") or raw
    return {
        "client_id": block["client_id"],
        "client_secret": block.get("client_secret", ""),
        "token_uri": block.get("token_uri", GOOGLE_TOKEN_URL),
    }


def _refresh_access_token(token_data: dict[str, Any], token_path: Path) -> str:
    cfg = _load_oauth_client_config()
    form = urllib.parse.urlencode(
        {
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "refresh_token": token_data["refresh_token"],
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        cfg["token_uri"],
        data=form,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        refreshed = json.loads(resp.read().decode("utf-8"))

    token_data["access_token"] = refreshed["access_token"]
    token_data["expires_at"] = int(time.time()) + int(refreshed.get("expires_in", 3600)) - 60
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(json.dumps(token_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return token_data["access_token"]


def get_access_token() -> str:
    """Obtain a valid OAuth 2.0 Bearer token (auto-refreshing if expired)."""
    direct = get_env("GEMINI_NOTEBOOK_ACCESS_TOKEN")
    if direct and not direct.lower().startswith("xxxx"):
        return direct

    token_path = _get_token_path()
    if not token_path.exists():
        raise ValueError(
            "Gemini Notebook OAuth token not found. Run `python3 scripts/roadmap.py auth-notebook` first, "
            "or pass `--notebook-url` manually."
        )
    token_data = json.loads(token_path.read_text(encoding="utf-8"))
    now_ts = int(time.time())
    if token_data.get("access_token") and int(token_data.get("expires_at", 0)) > now_ts:
        return token_data["access_token"]
    if token_data.get("refresh_token"):
        return _refresh_access_token(token_data, token_path)
    raise ValueError("Stored Gemini Notebook token expired and has no refresh_token. Re-run auth-notebook.")


def authorize_personal_oauth(port: int = 8765) -> Path:
    """One-time local browser OAuth 2.0 flow for Personal-mode Google account (no gcloud needed)."""
    cfg = _load_oauth_client_config()
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    state = uuid.uuid4().hex
    auth_params = urllib.parse.urlencode(
        {
            "client_id": cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": NOTEBOOK_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    auth_url = f"{GOOGLE_AUTH_URL}?{auth_params}"
    captured: dict[str, str] = {}

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            captured["code"] = (qs.get("code") or [""])[0]
            captured["state"] = (qs.get("state") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                "<html><body><h2>Gemini Notebook 認証が完了しました。</h2>"
                "<p>このタブを閉じてターミナルへ戻ってください。</p></body></html>".encode("utf-8")
            )

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
    print(f"ブラウザで以下の URL を開いて Google アカウントを認証してください:\n{auth_url}")
    try:
        webbrowser.open(auth_url)
    except Exception:
        pass
    server.handle_request()
    server.server_close()

    if captured.get("state") != state or not captured.get("code"):
        raise RuntimeError("OAuth callback failed or state mismatch.")

    form = urllib.parse.urlencode(
        {
            "code": captured["code"],
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        cfg["token_uri"],
        data=form,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        tok = json.loads(resp.read().decode("utf-8"))

    token_path = _get_token_path()
    token_path.parent.mkdir(parents=True, exist_ok=True)
    tok["expires_at"] = int(time.time()) + int(tok.get("expires_in", 3600)) - 60
    token_path.write_text(json.dumps(tok, ensure_ascii=False, indent=2), encoding="utf-8")
    token_path.chmod(0o600)
    return token_path


def _api_request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = get_access_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    quota_project = get_env("GEMINI_NOTEBOOK_QUOTA_PROJECT")
    if quota_project and not quota_project.lower().startswith("xxxx"):
        headers["x-goog-user-project"] = quota_project

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(f"{NOTEBOOK_API_BASE}{path}", data=data, method=method.upper(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini Notebook API {method} {path} failed ({exc.code}): {detail}") from exc


def _normalize_notebook_name(notebook_id_or_name: str) -> tuple[str, str]:
    raw = notebook_id_or_name.strip().rstrip("/")
    if raw.startswith("notebooks/"):
        return raw, raw.split("/", 1)[1]
    return f"notebooks/{raw}", raw


def create_notebook(display_name: str, dry_run: bool = False) -> dict[str, Any]:
    """Create a new Gemini Notebook via official REST API (`CreateNotebook`)."""
    if dry_run:
        fake_id = f"demo-{uuid.uuid4().hex[:12]}"
        return {
            "dry_run": True,
            "notebook_name": f"notebooks/{fake_id}",
            "notebook_id": fake_id,
            "display_name": display_name,
            "notebook_url": f"{NOTEBOOK_WEB_BASE}/{fake_id}",
        }

    resp = _api_request("POST", "/notebooks", {"displayName": display_name[:500]})
    nb_name = resp.get("name", "")
    nb_id = nb_name.split("/")[-1] if nb_name else ""
    nb_url = resp.get("webUrl") or (f"{NOTEBOOK_WEB_BASE}/{nb_id}" if nb_id else "")
    return {
        "dry_run": False,
        "notebook_name": nb_name,
        "notebook_id": nb_id,
        "display_name": resp.get("displayName", display_name),
        "notebook_url": nb_url,
    }


def add_web_source(
    notebook_id_or_name: str,
    url: str,
    display_name: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Add a Web page URL source to a Gemini Notebook (`CreateSource`)."""
    nb_name, _ = _normalize_notebook_name(notebook_id_or_name)
    body: dict[str, Any] = {
        "inputSpec": {"webContent": {"url": url.strip()}},
    }
    if display_name:
        body["displayName"] = display_name[:500]
    if dry_run:
        return {"dry_run": True, "endpoint": f"{NOTEBOOK_API_BASE}/{nb_name}/sources", "payload": body}
    return _api_request("POST", f"/{nb_name}/sources", body)


def add_youtube_source(
    notebook_id_or_name: str,
    url: str,
    display_name: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Add a YouTube video URL source to a Gemini Notebook (`CreateSource`)."""
    nb_name, _ = _normalize_notebook_name(notebook_id_or_name)
    body: dict[str, Any] = {
        "inputSpec": {"youtubeContent": {"url": url.strip()}},
    }
    if display_name:
        body["displayName"] = display_name[:500]
    if dry_run:
        return {"dry_run": True, "endpoint": f"{NOTEBOOK_API_BASE}/{nb_name}/sources", "payload": body}
    return _api_request("POST", f"/{nb_name}/sources", body)


def add_text_source(
    notebook_id_or_name: str,
    display_name: str,
    text_content: str,
    mime_type: str = "text/markdown",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Add an inline plain-text or Markdown source (`CreateSource`, up to 1 MB)."""
    nb_name, _ = _normalize_notebook_name(notebook_id_or_name)
    body: dict[str, Any] = {
        "displayName": display_name[:500],
        "inputSpec": {
            "textContent": {
                "content": text_content,
                "mimeType": mime_type,
            }
        },
    }
    if dry_run:
        return {"dry_run": True, "endpoint": f"{NOTEBOOK_API_BASE}/{nb_name}/sources", "payload": body}
    return _api_request("POST", f"/{nb_name}/sources", body)


def upload_file_source(
    notebook_id_or_name: str,
    file_path: str | Path,
    display_name: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Upload a local PDF / PPTX / DOCX / TXT / MD / Audio file (`UploadSource` multipart)."""
    p = Path(file_path).expanduser()
    if not p.exists() and not dry_run:
        raise FileNotFoundError(f"Source file not found: {p}")

    nb_name, _ = _normalize_notebook_name(notebook_id_or_name)
    mime_type, _ = mimetypes.guess_type(str(p))
    if not mime_type:
        mime_type = "application/pdf" if p.suffix.lower() == ".pdf" else "text/plain"

    name = (display_name or p.name)[:500]
    endpoint = f"{NOTEBOOK_UPLOAD_BASE}/{nb_name}/sources?uploadType=multipart"
    if dry_run:
        return {
            "dry_run": True,
            "endpoint": endpoint,
            "display_name": name,
            "mime_type": mime_type,
            "file_path": str(p),
        }

    file_bytes = p.read_bytes()
    boundary = f"plannerhub_{uuid.uuid4().hex}"
    meta_json = json.dumps({"displayName": name}, ensure_ascii=False).encode("utf-8")
    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + meta_json + (
        f"\r\n--{boundary}\r\n"
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    token = get_access_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": f"multipart/related; boundary={boundary}",
    }
    quota_project = get_env("GEMINI_NOTEBOOK_QUOTA_PROJECT")
    if quota_project and not quota_project.lower().startswith("xxxx"):
        headers["x-goog-user-project"] = quota_project

    req = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini Notebook UploadSource failed ({exc.code}): {detail}") from exc


def list_sources(notebook_id_or_name: str) -> dict[str, Any]:
    """List sources currently ingested in a Gemini Notebook."""
    nb_name, _ = _normalize_notebook_name(notebook_id_or_name)
    return _api_request("GET", f"/{nb_name}/sources")
