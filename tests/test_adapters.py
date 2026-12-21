"""Each adapter against a stand-in server that speaks the same wire protocol as the real project."""
import json
import sys
from pathlib import Path

from aieval.adapters import make_adapter
from tests.conftest import Reply


def test_openai_adapter_streams_and_times_first_token(http_server):
    seen = {}

    def h(method, path, headers, body):
        seen["body"], seen["auth"] = json.loads(body), headers.get("authorization")
        chunks = [{"choices": [{"delta": {"content": "Hel"}}]}, {"choices": [{"delta": {"content": "lo"}}]}]
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return Reply(body=sse, ctype="text/event-stream")
    url = http_server(h)
    a = make_adapter({"type": "openai", "url": url + "/v1", "model": "m1", "token": "sk-test"}, Path("."))
    r = a.call({"system": "be brief", "prompt": "hi"}, {})
    assert r.text == "Hello" and r.error is None and r.ttft_ms is not None
    assert seen["body"]["model"] == "m1" and seen["body"]["messages"][0]["role"] == "system"
    assert seen["auth"] == "Bearer sk-test"


def test_openai_adapter_reports_http_errors(http_server):
    url = http_server(lambda *a: Reply(status=404, body={"error": "model not found"}))
    r = make_adapter({"type": "ollama", "url": url + "/v1", "model": "x"}, Path(".")).call({"prompt": "hi"}, {})
    assert r.status == 404 and "model not found" in r.error


def test_adigpt_adapter_parses_sse_events_and_runs_incognito(http_server):
    seen = {}

    def h(method, path, headers, body):
        if path == "/api/status":
            return Reply(body={"ok": True})
        seen["body"] = json.loads(body)
        events = [{"type": "start", "conversation_id": 1},
                  {"type": "sources", "sources": [{"n": 1, "title": "a", "path": "/c/orion.md", "preview": "port 8431"}]},
                  {"type": "tool", "name": "calculator", "arguments": {"expression": "2+2"}, "result": "4"},
                  {"type": "token", "text": "Port 8431 "}, {"type": "token", "text": "[S1]"},
                  {"type": "verify", "abstained": False, "ok": True}, {"type": "done", "stats": {"tokens": 5}}]
        return Reply(body="".join(f"data: {json.dumps(e)}\n\n" for e in events), ctype="text/event-stream")
    url = http_server(h)
    a = make_adapter({"type": "adigpt", "url": url, "defaults": {"use_docs": True}}, Path("."))
    assert a.health() is None
    r = a.call({"message": "port?"}, {})
    assert r.text == "Port 8431 [S1]" and r.sources == ["/c/orion.md"]
    assert r.tools[0]["name"] == "calculator" and r.data == {"abstain": False}
    assert seen["body"]["incognito"] is True and seen["body"]["use_docs"] is True
    assert r.meta["source_previews"] == ["port 8431"]


def test_adigpt_adapter_takes_the_revised_text(http_server):
    events = [{"type": "token", "text": "Port 8431."}, {"type": "revision", "text": "Port 8431 [S1]."},
              {"type": "verify", "abstained": False, "ok": True, "auto_cited": 1}, {"type": "done", "stats": {}}]
    url = http_server(lambda *a: Reply(body="".join(f"data: {json.dumps(e)}\n\n" for e in events),
                                       ctype="text/event-stream"))
    r = make_adapter({"type": "adigpt", "url": url}, Path(".")).call({"message": "port?"}, {})
    assert r.text == "Port 8431 [S1]." and r.meta["drafts"] == ["Port 8431."] and r.data["revised"] is True


def test_local_rag_adapter_chat_and_search(http_server):
    def h(method, path, headers, body):
        if headers.get("authorization") != "Bearer tok":
            return Reply(status=401, body={"error": "missing or wrong token"})
        if path.startswith("/api/search"):
            assert "mode=keyword" in path
            return Reply(body={"hits": [{"source": "/d/kafka.md", "text": "retention 7 days"}], "abstain": False})
        if b"revise me" in body:
            lines = [{"type": "sources", "abstain": False, "query": "q", "sources": [{"path": "/d/k.md", "preview": "p"}]},
                     {"type": "token", "text": "[1]"},
                     {"type": "verification", "checked": 1, "unsupported": 0, "citation_errors": 0},
                     {"type": "revision", "text": "Retention is seven days [1]."}, {"type": "done"}]
            return Reply(body="".join(json.dumps(x) + "\n" for x in lines), ctype="application/x-ndjson")
        lines = [{"type": "sources", "abstain": True, "query": "q", "sources": [{"path": "/d/x.md", "preview": "p"}]},
                 {"type": "token", "text": "I couldn't find anything about that in the indexed files."}, {"type": "done"}]
        return Reply(body="".join(json.dumps(x) + "\n" for x in lines), ctype="application/x-ndjson")
    url = http_server(h)
    a = make_adapter({"type": "local-rag", "url": url, "token": "tok"}, Path("."))
    r = a.call({"question": "redis ttl?"}, {})
    assert r.data["abstain"] is True and r.sources == ["/d/x.md"] and "couldn't find" in r.text
    s = a.call({"question": "kafka retention", "search": True, "mode": "keyword"}, {})
    assert s.sources == ["/d/kafka.md"] and "retention" in s.text
    revised = a.call({"question": "revise me"}, {})
    assert revised.text == "Retention is seven days [1]." and revised.meta["drafts"] == ["[1]"]
    assert revised.data["revised"] is True and revised.data["verification"]["checked"] == 1
    bad = make_adapter({"type": "local-rag", "url": url}, Path(".")).call({"question": "x"}, {})
    assert bad.status == 401 and bad.error


def test_command_adapter_runs_agent_and_collects_files(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(
        "import sys, pathlib\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('--out') + 1])\n"
        "(out / 'tests').mkdir(parents=True)\n"
        "(out / 'report.md').write_text('Differences found: ' + sys.argv[-1])\n"
        "(out / 'tests' / 'T.java').write_text('@Test')\n"
        "print('done')\n")
    a = make_adapter({"type": "command", "cwd": str(tmp_path), "report": "report.md",
                      "command": [sys.executable, "agent.py", "--out", "{out}"]}, tmp_path)
    assert a.health() is None
    r = a.call({"args": ["{case_id}"]}, {"case_id": "c7"})
    assert r.exit_code == 0 and r.text == "Differences found: c7"
    assert set(r.files) == {"report.md", "tests/T.java"} and r.meta["stdout"].strip() == "done"


def test_command_adapter_timeout_and_missing_dir(tmp_path):
    a = make_adapter({"type": "command", "cwd": str(tmp_path), "timeout": 1,
                      "command": [sys.executable, "-c", "import time; time.sleep(5)"]}, tmp_path)
    assert "timed out" in a.call({}, {}).error
    missing = make_adapter({"type": "command", "cwd": str(tmp_path / "nope"), "command": ["true"]}, tmp_path)
    assert "does not exist" in missing.health()


def _fake_mcp(tokens: dict, sse: bool = False):
    """A Streamable HTTP MCP server: sessions, bearer auth, scopes per tool, JSON or SSE replies."""
    scopes = {"compare_edi_environments": "edi:read", "get_order_status": "orders:read"}
    state = {"calls": []}

    def h(method, path, headers, body):
        auth = headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        if token not in tokens:
            return Reply(status=401, body={"error": "unauthorized"},
                         headers={"WWW-Authenticate": 'Bearer resource_metadata="http://x/.well-known/oauth-protected-resource"'})
        try:
            msg = json.loads(body)
        except ValueError:
            return Reply(status=400, body={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        state["calls"].append((msg.get("method"), headers.get("mcp-session-id"), headers.get("mcp-method")))
        if msg.get("method") == "initialize":
            return Reply(body={"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18"}},
                         headers={"Mcp-Session-Id": f"s-{token}"})
        if "id" not in msg:
            return Reply(status=202, body="")
        if headers.get("mcp-session-id") != f"s-{token}":
            return Reply(status=400, body={"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": "no session"}})
        if msg["method"] == "tools/list":
            result = {"tools": [{"name": n, "description": f"{n} Read-only."} for n in scopes]}
        else:
            name = msg["params"]["name"]
            if scopes.get(name) not in tokens[token]:
                reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "Access Denied"}}
                return Reply(body=f"event: message\ndata: {json.dumps(reply)}\n\n" if sse else reply,
                             ctype="text/event-stream" if sse else "application/json")
            payload = {"success": True, "differencesFound": 6}
            result = {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": False}
        reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        if sse:
            return Reply(body=f"event: message\ndata: {json.dumps(reply)}\n\n", ctype="text/event-stream")
        return Reply(body=reply)
    return h, state


def test_mcp_adapter_auth_profiles_sessions_and_scopes(http_server, tmp_path):
    for sse in (False, True):
        h, state = _fake_mcp({"eng-token": {"edi:read"}, "ord-token": {"orders:read"}}, sse=sse)
        url = http_server(h)
        tok = tmp_path / "tok.sh"
        tok.write_text("#!/bin/sh\necho ord-token\n")
        tok.chmod(0o755)
        a = make_adapter({"type": "mcp", "url": url, "auth": {"engineering": {"token": "eng-token"},
                                                              "orders": {"token_command": str(tok)}}}, tmp_path)
        listed = a.call({"auth": "engineering", "method": "tools/list"}, {})
        assert listed.status == 200 and "compare_edi_environments" in listed.text
        ok = a.call({"auth": "engineering", "tool": "compare_edi_environments", "arguments": {"lineOfBusiness": "medical"}}, {})
        assert ok.data["content_json"]["differencesFound"] == 6
        denied = a.call({"auth": "orders", "tool": "compare_edi_environments", "arguments": {}}, {})
        assert "error" in denied.data
        anon = a.call({"auth": "none", "method": "tools/list", "session": False}, {})
        assert anon.status == 401 and "resource_metadata" in anon.meta["headers"]["www-authenticate"]
        assert a.call({"auth": "invalid", "method": "tools/list"}, {}).status == 401
        raw = a.call({"auth": "engineering", "raw": '{"jsonrpc": '}, {})
        assert raw.status == 400
        # one initialize per profile, reused afterwards, and the 2026 Mcp-Method header is sent
        inits = [c for c in state["calls"] if c[0] == "initialize"]
        assert len(inits) == 2
        assert ("tools/list", "s-eng-token", "tools/list") in state["calls"]
        a.close()


def test_mcp_adapter_unknown_profile_is_reported(http_server):
    h, _ = _fake_mcp({})
    a = make_adapter({"type": "mcp", "url": http_server(h)}, Path("."))
    r = a.call({"auth": "admin", "method": "tools/list"}, {})
    assert "unknown auth profile" in r.error


def test_http_adapter_auth_profiles_headers_and_json(http_server):
    seen = []

    def h(method, path, headers, body):
        seen.append((method, path, headers.get("authorization"), headers.get("x-suite"), body))
        if path == "/open":
            return Reply(body={"id": "C-7", "items": [{"n": 1}]}, headers={"x-session": "s-42"})
        return Reply(status=201, body="plain text, not json", ctype="text/plain")
    url = http_server(h)
    target = {"type": "http", "url": url, "headers": {"x-suite": "yes"}, "default_auth": "app",
              "auth": {"app": {"bearer": "test-token"}, "lead": {"basic": "lead", "password": "pw-1"},
                       "env": {"basic": ["ops", "AIEVAL_TEST_PW_UNSET"]}}}
    a = make_adapter(target, Path("."))
    first = a.call({"method": "POST", "path": "/open", "json": {"q": 1}}, {})
    assert first.status == 200 and first.data["id"] == "C-7" and first.meta["headers"]["x-session"] == "s-42"
    assert seen[0][:4] == ("POST", "/open", "Bearer test-token", "yes") and json.loads(seen[0][4]) == {"q": 1}

    # values from an earlier case: a JSON path and a response header
    previous = {"open": first}
    second = a.call({"method": "POST", "path": "/cases/{{open:id}}/approve", "auth": "lead",
                     "headers": {"x-ref": "{{open:headers.x-session}}"}, "body": "raw"}, {"previous": previous})
    assert seen[1][1] == "/cases/C-7/approve" and seen[1][2] == "Basic bGVhZDpwdy0x" and seen[1][4] == b"raw"
    assert second.status == 201 and second.data == {"_raw": "plain text, not json"}

    # a missing reference, an unknown profile and an unset password are case errors, not crashes
    assert "no such value" in a.call({"path": "/x/{{open:nope}}"}, {"previous": previous}).error
    assert "unknown auth profile" in a.call({"path": "/x", "auth": "nobody"}, {}).error
    assert "AIEVAL_TEST_PW_UNSET" in a.call({"path": "/x", "auth": "env"}, {}).error
    assert a.call({"path": "/x", "auth": "none"}, {}).error is None and seen[-1][2] is None


def test_http_adapter_base_url_without_path_has_no_trailing_slash(http_server):
    paths = []
    url = http_server(lambda m, p, h, b: paths.append(p) or Reply(body={}))
    make_adapter({"type": "http", "url": url + "/mcp"}, Path(".")).call({"method": "POST", "json": {}}, {})
    assert paths == ["/mcp"]


def test_http_adapter_body_file_size_and_chunked(http_server, tmp_path):
    seen = []
    url = http_server(lambda m, p, h, b: seen.append((h, b)) or Reply(body={}))
    (tmp_path / "file.x12").write_text("ISA*00~")
    a = make_adapter({"type": "http", "url": url}, tmp_path)
    a.call({"method": "POST", "path": "/f", "body_file": "file.x12"}, {})
    a.call({"method": "POST", "path": "/s", "body_size": 10}, {})
    a.call({"method": "POST", "path": "/c", "body": "abc", "chunked": True}, {})
    assert seen[0][1] == b"ISA*00~" and seen[1][1] == b"a" * 10
    assert "content-length" not in seen[2][0] and seen[2][0].get("transfer-encoding") == "chunked"


def test_a_stream_that_never_ends_is_cut_at_the_timeout(tmp_path):
    """A model in a loop keeps sending tokens, so the HTTP read timeout never fires."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Endless(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b'data: {"type": "token", "text": "again "}\n\n')
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Endless)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        t0 = time.perf_counter()
        r = make_adapter({"type": "adigpt", "url": url, "timeout": 1}, tmp_path).call({"message": "hi"}, {})
        assert time.perf_counter() - t0 < 5
        assert "no complete answer within 1 s" in r.error and r.text.startswith("again")
    finally:
        srv.shutdown()


def test_http_adapter_reads_a_key_the_setup_saved(http_server, tmp_path):
    seen = []
    url = http_server(lambda m, p, h, b: seen.append(h.get("authorization")) or Reply(body={}))
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "alice").write_text("lrag_test_value\n")
    a = make_adapter({"type": "http", "url": url, "auth": {"alice": {"bearer_file": "keys/alice"},
                                                           "gone": {"bearer_file": "keys/missing"}}}, tmp_path)
    a.call({"path": "/x", "auth": "alice"}, {})
    assert seen == ["Bearer lrag_test_value"]
    assert "has no token" in a.call({"path": "/x", "auth": "gone"}, {}).error
