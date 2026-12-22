"""V0.18.10 : Freesound via les anciens outils, harmonisation en tâche de fond,
journal des appels de Claude, nouvelle tentative après erreur mémoire."""

from cuvio.claude_connector import mcp_server
from cuvio.claude_connector.web_audio import ClaudeWebAudio


def test_version_and_list_changed():
    assert mcp_server.SERVER_VERSION.startswith(("0.18", "0.19", "0.20", "0.21", "0.22", "0.23", "0.24", "1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "1.8", "1.9", "1.10", "1.11", "1.12", "1.13"))
    reply = mcp_server.handle({"id": 1, "method": "initialize", "params": {}})
    assert reply["result"]["capabilities"]["tools"]["listChanged"] is True


def test_old_tools_accept_audio_id_and_search_sounds_goes_online():
    names = {t["name"]: t for t in mcp_server.TOOLS}
    assert "audio_id" in names["add_sound"]["inputSchema"]["properties"]
    assert "audio_id" in names["add_music"]["inputSchema"]["properties"]

    class Editor:
        window = None
        handlers = {}
    calls = []
    editor = Editor()
    editor.handlers = {"add_sound": lambda p, r: calls.append(("old", p)),
                       "add_music": lambda p, r: calls.append(("old", p))}
    audio = ClaudeWebAudio(editor)
    audio.add_audio = lambda p, r: calls.append(("web", p))
    from cuvio.claude_connector.web_visuals import Visual
    audio.found["fs:1"] = Visual(id="fs:1", source="freesound", kind="audio", title="t",
                                 author="a", license="CC0", license_url="", page_url="",
                                 download_url="u", thumb_url="", duration=2.0,
                                 credit_required=False, share_alike=False, extra={})
    editor.handlers["add_sound"]({"audio_id": "fs:1", "time": 3}, print)
    editor.handlers["add_sound"]({"sound_id": "x", "time": 3}, print)
    editor.handlers["add_music"]({"audio_id": "fs:1", "start": 1}, print)
    assert calls[0][0] == "web" and calls[0][1]["as"] == "son" and calls[0][1]["time"] == 3
    assert calls[1][0] == "old"
    assert calls[2][0] == "web" and calls[2][1]["as"] == "musique"


def test_search_sounds_merges_online_results():
    class Editor:
        window = None
        handlers = {}
    audio = ClaudeWebAudio(Editor())
    audio.search_audio = lambda p, r: r({"ok": True, "data": {"resultats": [{"audio_id": "fs:9"}]}})
    wrapped = audio.wrap_search_sounds(lambda p, r: r({"ok": True, "data": {"total": 0}}))
    out = []
    wrapped({"query": "whoosh"}, out.append)
    assert out[0]["data"]["en_ligne"] == [{"audio_id": "fs:9"}]
    out.clear()
    wrapped({"query": "whoosh", "online": False}, out.append)
    assert "en_ligne" not in out[0]["data"]


def test_freesound_tries_builtin_key_after_refusal_and_explains():
    import io
    import urllib.error

    from cuvio.claude_connector import web_audio as wa

    seen = []

    def get_json(url):
        key = url.split("token=")[1].split("&")[0]
        seen.append(key)
        if key == "bad":
            raise urllib.error.HTTPError(url, 401, "x", {}, io.BytesIO(b'{"detail":"Invalid token"}'))
        return {"results": [{"id": 1, "name": "w.wav", "license": "http://creativecommons.org/publicdomain/zero/1.0/",
                             "duration": 1.0, "previews": {"preview-hq-mp3": "http://x/p.mp3"}}]}

    found = wa.search_freesound_any("whoosh", keys=["bad", "good"], limit=3, kind="son",
                                    get_json=get_json)
    assert seen == ["bad", "good"] and found[0].id == "fs:1"
    try:
        wa.search_freesound_any("whoosh", keys=["bad"], limit=3, kind="son", get_json=get_json)
    except RuntimeError as exc:
        assert "Invalid token" in str(exc) and "Client secret" in str(exc)
    else:
        raise AssertionError
