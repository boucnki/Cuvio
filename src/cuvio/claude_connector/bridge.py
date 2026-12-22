"""Pont local entre le connecteur Claude et Cuvio (V0.18.0).

Cuvio écoute sur 127.0.0.1 (jamais sur le réseau), sur un port choisi par le
système, et écrit le port et un code secret tiré au hasard dans le fichier du
pont. Le connecteur lancé par Claude Desktop lit ce fichier, envoie une ligne
JSON et reçoit une ligne JSON.

Chaque demande est exécutée sur le fil de l'interface Qt (comme un clic) : le fil
du serveur attend la réponse. Le gestionnaire reçoit ``reply`` et peut répondre
plus tard (ex. attendre qu'une image soit prête).
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import socketserver
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot

from cuvio.claude_connector.mcp_server import BRIDGE_PROTOCOL, bridge_file

MAX_REQUEST_BYTES = 1 << 20
REPLY_TIMEOUT_S = 80.0

Handler = Callable[[str, dict, Callable[[dict], None]], None]


class _Pending:
    def __init__(self, method: str, params: dict) -> None:
        self.method = method
        self.params = params
        self.answer: dict | None = None
        self.done = threading.Event()

    def reply(self, answer: dict) -> None:
        if not self.done.is_set():
            self.answer = answer
            self.done.set()


class ClaudeBridge(QObject):
    """Serveur du pont. ``handler(method, params, reply)`` tourne sur le fil Qt."""

    _incoming = Signal(object)
    activity = Signal(str)            # nom de l'outil demandé par Claude
    called = Signal(object)           # V0.18.12 : outil terminé (nom, durée, réussite, erreur)
    runningChanged = Signal(bool)

    def __init__(self, handler: Handler, parent: QObject | None = None, *,
                 path: Path | None = None) -> None:
        super().__init__(parent)
        self._handler = handler
        self._path = Path(path) if path else bridge_file()
        # V1.13.0 : l'ancienne extension « CutDeck » de Claude Desktop (installée avant la
        # V0.24) cherche le pont dans %LOCALAPPDATA%\CutDeck : on l'y écrit aussi.
        self._legacy = legacy_bridge_file() if path is None else None
        self._server: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.token = ""
        self.port = 0
        self.client_name = ""         # V0.23.1 : l'application qui pilote (Claude, ChatGPT…)
        self._incoming.connect(self._dispatch, Qt.ConnectionType.QueuedConnection)

    # -- démarrage -----------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def path(self) -> Path:
        return self._path

    def start(self) -> bool:
        if self._server is not None:
            return True
        bridge = self

        class _Request(socketserver.StreamRequestHandler):
            def handle(self) -> None:  # noqa: D401 - fil du serveur
                bridge._serve_one(self.rfile, self.wfile)

        class _Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False

        try:
            server = _Server(("127.0.0.1", 0), _Request)
        except OSError:
            return False
        self.token = secrets.token_urlsafe(24)
        self.port = int(server.server_address[1])
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temp = self._path.with_suffix(".tmp")
            from cuvio import __version__

            payload = json.dumps({
                "protocol": BRIDGE_PROTOCOL, "port": self.port, "token": self.token,
                "pid": os.getpid(), "version": __version__,
            })
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, self._path)
        except OSError:
            server.server_close()
            return False
        if self._legacy is not None:
            write_legacy_bridge(self._legacy, payload)
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="cuvio-claude",
                                        kwargs={"poll_interval": 0.25}, daemon=True)
        self._thread.start()
        self.runningChanged.emit(True)
        return True

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        for path in (self._path, self._legacy):
            if path is None:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("token") == self.token:   # ne pas effacer celui d'un autre Cuvio
                    path.unlink()
            except (OSError, ValueError):
                pass
        self.token = ""
        self.port = 0
        self.runningChanged.emit(False)

    # -- une demande (fil du serveur) ----------------------------------------------

    def _serve_one(self, rfile, wfile) -> None:
        line = rfile.readline(MAX_REQUEST_BYTES + 1)
        answer = self._answer_for(line)
        try:
            wfile.write(json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n")
            wfile.flush()
        except OSError:
            pass

    def _answer_for(self, line: bytes) -> dict:
        if len(line) > MAX_REQUEST_BYTES:
            return {"ok": False, "error": "Demande trop grande."}
        try:
            request = json.loads(line.decode("utf-8"))
            token = str(request.get("token") or "")
            method = str(request.get("method") or "")
            params = request.get("params") or {}
            client = str(request.get("client") or "")[:60]
        except (ValueError, AttributeError):
            return {"ok": False, "error": "Demande illisible."}
        if not self.token or not hmac.compare_digest(token, self.token):
            return {"ok": False, "error": "Code du pont refusé : relance le connecteur."}
        if not isinstance(params, dict):
            return {"ok": False, "error": "Paramètres invalides."}
        if client:
            self.client_name = client
        pending = _Pending(method, params)
        started = time.monotonic()
        self._incoming.emit(pending)
        if not pending.done.wait(REPLY_TIMEOUT_S):
            pending.reply({"ok": False, "error": "Cuvio n'a pas répondu à temps."})
        answer = pending.answer or {"ok": False, "error": "Pas de réponse."}
        try:    # V0.18.10 : les appels de Claude figurent dans le diagnostic
            from cuvio.services.diagnostic_service import diagnostic_log

            if method != "__tools__":
                self.called.emit({"tool": method, "ms": round((time.monotonic() - started) * 1000),
                                  "ok": bool(answer.get("ok")),
                                  "error": str(answer.get("error") or "")[:300],
                                  "message": str((answer.get("data") or {}).get("message") or "")[:200]
                                  if isinstance(answer.get("data"), dict) else ""})
                diagnostic_log("claude_tool", tool=method, ms=round((time.monotonic() - started) * 1000),
                               ok=bool(answer.get("ok")), params=sorted(params)[:12], client=client or None,
                               error=str(answer.get("error") or "")[:160] or None)
        except Exception:  # noqa: BLE001 - jamais gêner Claude
            pass
        return answer

    # -- exécution (fil Qt) --------------------------------------------------------

    @Slot(object)
    def _dispatch(self, pending: _Pending) -> None:
        self.activity.emit(pending.method)
        try:
            self._handler(pending.method, pending.params, pending.reply)
        except Exception as exc:  # noqa: BLE001 - une erreur ne doit pas bloquer Claude
            pending.reply({"ok": False, "error": f"Erreur dans Cuvio : {exc}"})


def legacy_bridge_file() -> Path | None:
    """Le pont de l'ancien CutDeck, seulement sur un PC où CutDeck a existé."""

    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    folder = Path(local) / "CutDeck"
    return folder / "claude-bridge.json" if folder.is_dir() else None


def write_legacy_bridge(path: Path, payload: str) -> bool:
    """Pont + relais : l'ancienne extension CutDeck (V0.18) passe la main toute seule
    à une copie plus récente de ``mcp_server.py`` rangée dans ``CutDeck\\Claude`` ;
    on y met celle de Cuvio (qui parle au pont de Cuvio, avec tous ses outils)."""

    try:
        temp = path.with_suffix(".tmp")
        temp.write_text(payload, encoding="utf-8")
        os.replace(temp, path)
        from cuvio.claude_connector import mcp_server

        relay = path.parent / "Claude" / "mcp_server.py"
        source = Path(mcp_server.__file__).read_bytes()
        if not relay.is_file() or relay.read_bytes() != source:
            relay.parent.mkdir(parents=True, exist_ok=True)
            relay.write_bytes(source)
        return True
    except OSError:
        return False


def port_is_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
            return True
    except OSError:
        return False
