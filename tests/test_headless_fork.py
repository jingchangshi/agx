#!/usr/bin/env python3
r"""Offline deterministic regression test suite for agx-headless fork.

Covers:
1. Edge Copy as cURL (bash `\` and Windows cmd `^`) simultaneous Cookie + Win11 Edge UA extraction,
   session_state.json persistence, and config.json proxy/UA wiring in `_build_curl_config`.
2. Passive Set-Cookie atomic writeback: concurrent safety, whitelist filtering, preserving untouched
   __Secure-1PSID, explicit deletion handling, 0600 permissions, and real 127.0.0.1 HTTP dump-header.
3. End-to-end 1061 auto-healing without local Chrome via real 127.0.0.1 mock HTTP server:
   1061 -> RotateCookies -> refresh __Secure-1PSIDTS -> perform_sync -> retry succeeds;
   plus `agx keepalive --once` (both empty-cookie safe skip and live mock rotate).
4. Controlled MCP local code slicer `_pack_safe_context_files`:
   valid line-range slicing + sha256 audit ledger, and hard rejection of `../../etc/passwd`,
   symlink escape, `.env`, `cookie.txt`, `.git/config`, NUL binary file, >64KB slice, >256KB total,
   >12 slices, and verifying `@file` in prompt is never expanded.
5. `TMUX=1` OSC 52 DCS passthrough sequence generation and TTY write via `write_clipboard`.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


WIN11_EDGE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
)


class _IsolatedAgxHomeMixin:
    """Provides an isolated AGX_HOME temporary directory and cleans up module-level paths."""

    def _setup_isolated_home(self) -> Path:
        self._tmp_ctx = tempfile.TemporaryDirectory(prefix="agx_test_home_")
        base = Path(self._tmp_ctx.name).resolve()
        os.chmod(base, 0o700)

        import agx_cli as ga
        import headless_refresh as hr

        self._orig_paths = {
            "BASE_DIR": ga.BASE_DIR,
            "COOKIE_FILE": ga.COOKIE_FILE,
            "STATE_FILE": ga.STATE_FILE,
            "STATE_LOCK_FILE": ga.STATE_LOCK_FILE,
            "CONFIG_FILE": ga.CONFIG_FILE,
            "KEEPALIVE_LOG_FILE": ga.KEEPALIVE_LOG_FILE,
            "ENV_FILE": ga.ENV_FILE,
            "REPL_HISTORY_FILE": ga.REPL_HISTORY_FILE,
            "LAST_ROTATE_TS": hr._LAST_ROTATE_TS,
        }
        ga.BASE_DIR = base
        ga.COOKIE_FILE = base / "cookie.txt"
        ga.STATE_FILE = base / "session_state.json"
        ga.STATE_LOCK_FILE = base / ".session_state.lock"
        ga.CONFIG_FILE = base / "config.json"
        ga.KEEPALIVE_LOG_FILE = base / "keepalive.log"
        ga.ENV_FILE = base / "session.env"
        ga.REPL_HISTORY_FILE = base / ".repl_history"
        hr._LAST_ROTATE_TS = 0.0
        return base

    def _teardown_isolated_home(self) -> None:
        import agx_cli as ga
        import headless_refresh as hr

        for k, v in self._orig_paths.items():
            if k == "LAST_ROTATE_TS":
                hr._LAST_ROTATE_TS = v
            else:
                setattr(ga, k, v)
        self._tmp_ctx.cleanup()


class TestEdgeCurlAndConfig(_IsolatedAgxHomeMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.base = self._setup_isolated_home()

    def tearDown(self) -> None:
        self._teardown_isolated_home()

    def test_edge_bash_curl_extracts_cookie_and_ua(self) -> None:
        import agx_cli as ga

        raw_bash = (
            "curl 'https://gemini.google.com/agent' \\\n"
            "  -H 'accept: text/html' \\\n"
            f"  -H 'user-agent: {WIN11_EDGE_UA}' \\\n"
            "  -b '__Secure-1PSID=psid_val_1; SAPISID=sapi_val_1; __Secure-1PSIDTS=ts_val_1'"
        )
        cookie_str = ga.parse_cookie_input(raw_bash)
        ua = ga.extract_user_agent_from_raw(raw_bash)
        self.assertEqual(ua, WIN11_EDGE_UA)
        ck = ga.cookie_to_dict(cookie_str)
        self.assertEqual(ck["__Secure-1PSID"], "psid_val_1")
        self.assertEqual(ck["SAPISID"], "sapi_val_1")

        ok = ga.save_cookie_and_report(raw_bash)
        self.assertTrue(ok)
        self.assertEqual(ga.load_state().get("user_agent"), WIN11_EDGE_UA)
        self.assertEqual(stat.S_IMODE(ga.COOKIE_FILE.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(ga.STATE_FILE.stat().st_mode), 0o600)

    def test_edge_cmd_curl_extracts_cookie_and_ua(self) -> None:
        import agx_cli as ga

        raw_cmd = (
            'curl ^"https://gemini.google.com/agent^" ^\r\n'
            f'  -H ^"user-agent: {WIN11_EDGE_UA}^" ^\r\n'
            '  -H ^"cookie: __Secure-1PSID=cmd_psid; SAPISID=cmd_sapi; __Secure-1PSIDCC=cmd_cc^"'
        )
        cookie_str = ga.parse_cookie_input(raw_cmd)
        ua = ga.extract_user_agent_from_raw(raw_cmd)
        self.assertEqual(ua, WIN11_EDGE_UA)
        ck = ga.cookie_to_dict(cookie_str)
        self.assertEqual(ck["__Secure-1PSID"], "cmd_psid")
        self.assertEqual(ck["__Secure-1PSIDCC"], "cmd_cc")

    def test_curl_config_uses_persisted_proxy_and_ua_in_clean_env(self) -> None:
        import agx_cli as ga

        ga.save_config({"proxy": "http://127.0.0.1:17890"})
        ga.save_state({"user_agent": WIN11_EDGE_UA})

        saved_env = {k: os.environ.pop(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy") if k in os.environ}
        try:
            cfg = ga._build_curl_config("https://gemini.google.com/agent", dump_header_file="/tmp/hdr.txt")
            self.assertIn(f'user-agent = "{WIN11_EDGE_UA}"', cfg)
            self.assertIn('proxy = "http://127.0.0.1:17890"', cfg)
            self.assertIn('dump-header = "/tmp/hdr.txt"', cfg)

            # Env override takes precedence over persisted proxy
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:19999"
            cfg_override = ga._build_curl_config("https://gemini.google.com/agent")
            self.assertNotIn('proxy = "http://127.0.0.1:17890"', cfg_override)
        finally:
            os.environ.pop("HTTPS_PROXY", None)
            os.environ.update(saved_env)

    def test_config_subcommand_cli(self) -> None:
        import agx_cli as ga

        rc = ga.main(["config", "--proxy", "http://127.0.0.1:17890", "--user-agent", WIN11_EDGE_UA, "--allowed-roots", str(self.base)])
        self.assertEqual(rc, 0)
        cfg = ga.load_config()
        self.assertEqual(cfg["proxy"], "http://127.0.0.1:17890")
        self.assertEqual(cfg["user_agent"], WIN11_EDGE_UA)
        self.assertEqual(cfg["allowed_roots"], [str(self.base)])
        self.assertEqual(stat.S_IMODE(ga.CONFIG_FILE.stat().st_mode), 0o600)

        rc_clear = ga.main(["config", "--proxy", "clear", "--user-agent", "reset"])
        self.assertEqual(rc_clear, 0)
        cfg2 = ga.load_config()
        self.assertNotIn("proxy", cfg2)
        self.assertNotIn("user_agent", cfg2)


class TestPassiveSetCookieWriteback(_IsolatedAgxHomeMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.base = self._setup_isolated_home()
        import agx_cli as ga

        ga.write_secret_file(
            ga.COOKIE_FILE,
            "__Secure-1PSID=keep_me_psid; SAPISID=keep_sapi; __Secure-1PSIDCC=old_cc; NID=old_nid; SIDCC=old_sidcc\n",
        )

    def tearDown(self) -> None:
        self._teardown_isolated_home()

    def test_whitelist_filtering_deletion_and_permissions(self) -> None:
        import agx_cli as ga

        hdr = self.base / "resp.hdr"
        hdr.write_text(
            "HTTP/2 302\r\n"
            "set-cookie: __Secure-1PSIDCC=mid_cc; Path=/; Secure\r\n"
            "set-cookie: RANDOM_TRACKER=evil_junk; Path=/\r\n"
            "\r\n"
            "HTTP/2 200\r\n"
            "Set-Cookie: __Secure-1PSIDCC=final_cc_v2; Path=/; Secure\r\n"
            "set-cookie: SIDCC=; Max-Age=0; Path=/\r\n"
            "Set-Cookie: OTHER_UNLISTED=ignore_me; Path=/\r\n",
            encoding="utf-8",
        )
        changed = ga._absorb_response_set_cookies(hdr)
        self.assertEqual(changed, 2)

        ck = ga.cookie_to_dict(ga.COOKIE_FILE.read_text(encoding="utf-8"))
        self.assertEqual(ck["__Secure-1PSID"], "keep_me_psid")
        self.assertEqual(ck["SAPISID"], "keep_sapi")
        self.assertEqual(ck["__Secure-1PSIDCC"], "final_cc_v2")
        self.assertEqual(ck["NID"], "old_nid")
        self.assertNotIn("SIDCC", ck)
        self.assertNotIn("RANDOM_TRACKER", ck)
        self.assertNotIn("OTHER_UNLISTED", ck)
        self.assertEqual(stat.S_IMODE(ga.COOKIE_FILE.stat().st_mode), 0o600)

    def test_concurrent_set_cookie_absorption_no_lost_updates(self) -> None:
        import agx_cli as ga

        targets = [
            ("__Secure-1PSIDCC", "cc_thread_val"),
            ("__Secure-3PSIDCC", "cc3_thread_val"),
            ("NID", "nid_thread_val"),
            ("AEC", "aec_thread_val"),
        ]
        barrier = threading.Barrier(len(targets))
        errors: list[Exception] = []

        def worker(idx: int, name: str, val: str) -> None:
            try:
                hp = self.base / f"resp_{idx}.hdr"
                hp.write_text(f"HTTP/2 200\r\nset-cookie: {name}={val}; Path=/; Secure\r\n", encoding="utf-8")
                barrier.wait(timeout=5)
                ga._absorb_response_set_cookies(hp)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i, k, v)) for i, (k, v) in enumerate(targets)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertEqual(errors, [])
        ck = ga.cookie_to_dict(ga.COOKIE_FILE.read_text(encoding="utf-8"))
        self.assertEqual(ck["__Secure-1PSID"], "keep_me_psid")
        for k, v in targets:
            self.assertEqual(ck.get(k), v)
        self.assertEqual(stat.S_IMODE(ga.COOKIE_FILE.stat().st_mode), 0o600)


class _MockGeminiRotateServer:
    """Local 127.0.0.1 mock HTTP server simulating 1061 -> RotateCookies -> sync -> retry success."""

    def __init__(self) -> None:
        self.rotate_calls = 0
        self.sub_calls = 0
        self.last_rotate_headers: dict[str, str] = {}
        self.last_rotate_body = ""
        self.last_sub_ua = ""
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                if self.path.startswith("/agent"):
                    wiz = {
                        "SNlM0e": "mock_snlm0e_token",
                        "oPEP7c": "tester@example.com",
                        "S06Grb": "1234567890",
                        "cfb2h": "boq_gemini_test_bl",
                        "FdrFJe": "999888777",
                        "eptZe": "/_/BardChatUi",
                        "QrtxK": "0",
                    }
                    html = f"<html><script>window.WIZ_global_data = {json.dumps(wiz)};</script></html>"
                    body = html.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Set-Cookie", "NID=synced_nid_val; Path=/; Secure")
                    self.send_header("Set-Cookie", "UNLISTED_FOO=bar; Path=/")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.endswith("/graphql/xsrfToken"):
                    body = b"fresh_xsrf_token_999"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                clen = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(clen).decode("utf-8", errors="replace") if clen > 0 else ""

                if self.path == "/RotateCookies":
                    parent.rotate_calls += 1
                    parent.last_rotate_headers = {k.lower(): v for k, v in self.headers.items()}
                    parent.last_rotate_body = raw_body
                    body = b'["rotated"]'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Set-Cookie", "__Secure-1PSIDTS=fresh_ts_2026; Path=/; Secure")
                    self.send_header("Set-Cookie", "__Secure-1PSIDCC=fresh_cc_2026; Path=/; Secure")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if "/graphql/schemas/GEMINI_WEB_GRAPHQL/executeSubscription" in self.path:
                    parent.sub_calls += 1
                    parent.last_sub_ua = self.headers.get("User-Agent", "")
                    cookie_hdr = self.headers.get("Cookie", "")
                    if "__Secure-1PSIDTS=fresh_ts_2026" not in cookie_hdr:
                        payload = [{"errors": [{"code": 1061, "message": "Session expired"}]}]
                    else:
                        payload = [{
                            "data": {
                                "generate": {
                                    "phase": "COMPLETED",
                                    "conversationId": "c_mock_recovered",
                                    "requestId": "req_mock_1",
                                    "turn": {
                                        "response": {
                                            "selectedResponseId": "resp_mock_1",
                                            "modelResponses": [{
                                                "responseId": "resp_mock_1",
                                                "modelAttributionName": "Gemini 4 Carbon",
                                                "markdownResponse": "HEADLESS_ROTATE_RECOVERY_SUCCESS",
                                            }],
                                        }
                                    },
                                }
                            }
                        }]
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Set-Cookie", "__Secure-3PSIDCC=stream_cc_3; Path=/; Secure")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if "/data/batchexecute" in self.path:
                    body = b")]}'\n\n[]\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.send_response(404)
                self.end_headers()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class TestHeadless1061AutoHealAndKeepalive(_IsolatedAgxHomeMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.base = self._setup_isolated_home()
        self.mock_srv = _MockGeminiRotateServer()
        self.mock_srv.start()
        self._orig_origin = os.environ.get("AGX_ORIGIN")
        self._orig_rot = os.environ.get("AGX_ROTATE_COOKIES_URL")
        os.environ["AGX_ORIGIN"] = self.mock_srv.origin
        os.environ["AGX_ROTATE_COOKIES_URL"] = f"{self.mock_srv.origin}/RotateCookies"

    def tearDown(self) -> None:
        self.mock_srv.stop()
        if self._orig_origin is None:
            os.environ.pop("AGX_ORIGIN", None)
        else:
            os.environ["AGX_ORIGIN"] = self._orig_origin
        if self._orig_rot is None:
            os.environ.pop("AGX_ROTATE_COOKIES_URL", None)
        else:
            os.environ["AGX_ROTATE_COOKIES_URL"] = self._orig_rot
        self._teardown_isolated_home()

    def test_1061_triggers_headless_rotate_and_recovers(self) -> None:
        import agx_cli as ga

        initial_cookie = "__Secure-1PSID=psid_live; SAPISID=sapi_live; __Secure-1PSIDTS=expired_ts_old"
        ga.write_secret_file(ga.COOKIE_FILE, initial_cookie + "\n")
        state = {
            "logged_in": True,
            "authuser": "0",
            "rpc_prefix": "/_/BardChatUi",
            "graphql_xsrf": "old_xsrf",
            "bl": "boq_gemini_test_bl",
            "f_sid": "999888777",
            "snlm0e": "old_snlm0e",
            "user_agent": WIN11_EDGE_UA,
            "cookie_source": {"mode": "manual", "refreshed_at": "2026-01-01 00:00:00"},
        }
        ga.save_state(state)

        res = ga.stream_gemini_turn(
            "hello headless",
            state,
            initial_cookie,
            transport="http",
            timeout=15,
            allow_unauth=False,
            persist_conversation=False,
        )
        self.assertTrue(res["ok"], f"Expected recovery success, got: {res}")
        self.assertEqual(res["summary"]["text"], "HEADLESS_ROTATE_RECOVERY_SUCCESS")
        self.assertEqual(self.mock_srv.rotate_calls, 1)
        self.assertEqual(self.mock_srv.sub_calls, 2)
        self.assertEqual(self.mock_srv.last_rotate_body, '[658,"-0000000000"]')
        self.assertEqual(self.mock_srv.last_rotate_headers.get("origin"), "https://gemini.google.com")
        self.assertEqual(self.mock_srv.last_rotate_headers.get("user-agent"), WIN11_EDGE_UA)
        self.assertEqual(self.mock_srv.last_sub_ua, WIN11_EDGE_UA)

        updated_ck = ga.cookie_to_dict(ga.load_cookie())
        self.assertEqual(updated_ck["__Secure-1PSID"], "psid_live")
        self.assertEqual(updated_ck["__Secure-1PSIDTS"], "fresh_ts_2026")
        self.assertEqual(updated_ck["__Secure-1PSIDCC"], "fresh_cc_2026")
        self.assertEqual(updated_ck["__Secure-3PSIDCC"], "stream_cc_3")
        self.assertEqual(updated_ck["NID"], "synced_nid_val")
        self.assertNotIn("UNLISTED_FOO", updated_ck)

        updated_state = ga.load_state()
        self.assertEqual(updated_state["cookie_source"]["mode"], "headless_rotate")
        self.assertEqual(updated_state["user_agent"], WIN11_EDGE_UA)
        self.assertEqual(updated_state["graphql_xsrf"], "fresh_xsrf_token_999")

    def test_keepalive_once_skips_when_no_cookie_and_rotates_when_present(self) -> None:
        import agx_cli as ga

        rc_skip = ga.main(["keepalive", "--once"])
        self.assertEqual(rc_skip, 0)
        self.assertTrue(ga.KEEPALIVE_LOG_FILE.is_file())
        self.assertEqual(stat.S_IMODE(ga.KEEPALIVE_LOG_FILE.stat().st_mode), 0o600)
        self.assertIn("SKIP", ga.KEEPALIVE_LOG_FILE.read_text(encoding="utf-8"))

        ga.write_secret_file(ga.COOKIE_FILE, "__Secure-1PSID=psid_ka; SAPISID=sapi_ka; __Secure-1PSIDTS=old\n")
        rc_ok = ga.main(["keepalive", "--once"])
        self.assertEqual(rc_ok, 0)
        self.assertEqual(self.mock_srv.rotate_calls, 1)
        ck = ga.cookie_to_dict(ga.load_cookie())
        self.assertEqual(ck["__Secure-1PSIDTS"], "fresh_ts_2026")
        log_txt = ga.KEEPALIVE_LOG_FILE.read_text(encoding="utf-8")
        self.assertIn("OK", log_txt)
        self.assertNotIn("psid_ka", log_txt)


class TestSafeContextFilePacker(_IsolatedAgxHomeMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.base = self._setup_isolated_home()
        self._ws_ctx = tempfile.TemporaryDirectory(prefix="agx_test_ws_")
        self.ws = Path(self._ws_ctx.name).resolve()
        (self.ws / ".git").mkdir()
        (self.ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.ws / "src").mkdir()
        sample_lines = [f"line_{i:03d} = {i}" for i in range(1, 51)]
        (self.ws / "src" / "scheduler.py").write_text("\n".join(sample_lines) + "\n", encoding="utf-8")
        (self.ws / ".env").write_text("SECRET_KEY=topsecret\n", encoding="utf-8")
        (self.ws / "cookie.txt").write_text("__Secure-1PSID=nope\n", encoding="utf-8")
        (self.ws / "binfile.dat").write_bytes(b"hello\x00world\x00binary")

        # Outside file + symlink escape
        self._outside_ctx = tempfile.TemporaryDirectory(prefix="agx_outside_")
        self.outside = Path(self._outside_ctx.name).resolve()
        (self.outside / "outside.txt").write_text("outside secret\n", encoding="utf-8")
        os.symlink(self.outside / "outside.txt", self.ws / "escape_link.py")

    def tearDown(self) -> None:
        self._outside_ctx.cleanup()
        self._ws_ctx.cleanup()
        self._teardown_isolated_home()

    def test_valid_line_range_slicing_and_audit_metadata(self) -> None:
        import mcp_server as ms

        packed, ledger = ms._pack_safe_context_files(["src/scheduler.py:10-25"], str(self.ws))
        self.assertEqual(len(ledger), 1)
        meta = ledger[0]
        self.assertEqual(meta["path"], "src/scheduler.py")
        self.assertEqual(meta["lines"], "10-25")
        self.assertGreater(meta["bytes"], 0)
        self.assertEqual(len(meta["sha256"]), 64)
        self.assertIn("line_010 = 10", packed)
        self.assertIn("line_025 = 25", packed)
        self.assertNotIn("line_009 = 9", packed)
        self.assertNotIn("line_026 = 26", packed)

    def test_rejects_traversal_symlink_sensitive_binary_and_quota(self) -> None:
        import mcp_server as ms

        with self.assertRaises(PermissionError):
            ms._pack_safe_context_files(["../../etc/passwd"], str(self.ws))

        with self.assertRaises(PermissionError):
            ms._pack_safe_context_files(["escape_link.py"], str(self.ws))

        with self.assertRaises(PermissionError):
            ms._pack_safe_context_files([".env"], str(self.ws))

        with self.assertRaises(PermissionError):
            ms._pack_safe_context_files(["cookie.txt"], str(self.ws))

        with self.assertRaises(PermissionError):
            ms._pack_safe_context_files([".git/config"], str(self.ws))

        with self.assertRaises(ValueError):
            ms._pack_safe_context_files(["binfile.dat"], str(self.ws))

        # Single file > 64 KB rejected
        big_file = self.ws / "src" / "huge.py"
        big_file.write_text("a" * (70 * 1024), encoding="utf-8")
        with self.assertRaises(ValueError):
            ms._pack_safe_context_files(["src/huge.py"], str(self.ws))

        # Multi-slice total > 256 KB rejected (5 x 60 KB = 300 KB > 256 KB)
        multi_specs: list[str] = []
        for idx in range(5):
            p = self.ws / "src" / f"chunk_{idx}.txt"
            p.write_text("x" * (60 * 1024), encoding="utf-8")
            multi_specs.append(f"src/chunk_{idx}.txt")
        with self.assertRaises(ValueError):
            ms._pack_safe_context_files(multi_specs, str(self.ws))

        # > 12 slices rejected
        with self.assertRaises(ValueError):
            ms._pack_safe_context_files(["src/scheduler.py:1-2"] * 13, str(self.ws))

    def test_mcp_tool_schema_and_prompt_at_file_never_expanded(self) -> None:
        import mcp_server as ms

        by_name = {t["name"]: t for t in ms.TOOL_DEFINITIONS}
        for tname in ("agx_task_start", "agx_task_reply"):
            props = by_name[tname]["inputSchema"]["properties"]
            self.assertIn("context_files", props)
            self.assertIn("workspace_root", props)

        # Confirm prompt containing @src/scheduler.py is not expanded by packer when context_files omitted
        packed, ledger = ms._pack_safe_context_files(None, str(self.ws))
        self.assertEqual(packed, "")
        self.assertEqual(ledger, [])


class TestOsc52Clipboard(unittest.TestCase):
    def test_tmux_osc52_sequence_and_write_clipboard(self) -> None:
        import agx_cli as ga

        sample = "Hello Win11 剪贴板 2026!"
        expected_b64 = base64.b64encode(sample.encode("utf-8")).decode("ascii")
        expected_tmux = f"\x1bPtmux;\x1b\x1b]52;c;{expected_b64}\x07\x1b\\"
        expected_plain = f"\x1b]52;c;{expected_b64}\x07"

        self.assertEqual(ga.build_osc52_sequence(sample, in_tmux=True), expected_tmux)
        self.assertEqual(ga.build_osc52_sequence(sample, in_tmux=False), expected_plain)

        orig_tmux = os.environ.get("TMUX")
        os.environ["TMUX"] = "/tmp/tmux-1000/default,1234,0"
        try:
            with tempfile.NamedTemporaryFile(prefix="agx_tty_", delete=False) as tf:
                tty_path = tf.name
            try:
                ok = ga.write_clipboard(sample, tty_path=tty_path)
                self.assertTrue(ok)
                written = Path(tty_path).read_bytes().decode("ascii")
                self.assertEqual(written, expected_tmux)
            finally:
                Path(tty_path).unlink(missing_ok=True)
        finally:
            if orig_tmux is None:
                os.environ.pop("TMUX", None)
            else:
                os.environ["TMUX"] = orig_tmux


class TestInitAgyCommand(unittest.TestCase):
    def test_init_agy_generates_carbon_web_agent(self) -> None:
        import agx_cli as ga

        with tempfile.TemporaryDirectory(prefix="agx_init_agy_") as td:
            rc = ga.main(["init-agy", "--dir", td])
            self.assertEqual(rc, 0)
            out_file = Path(td) / ".agents" / "agents" / "carbon-web.md"
            self.assertTrue(out_file.is_file())
            txt = out_file.read_text(encoding="utf-8")
            self.assertIn("name: carbon-web", txt)
            self.assertIn("mainAgent: false", txt)
            self.assertIn("subagent: true", txt)
            self.assertIn("model: flash", txt)
            self.assertIn("tools:", txt)
            self.assertIn("- view_file", txt)
            self.assertIn("- grep_search", txt)
            self.assertNotIn("invoke_subagent", txt)
            self.assertNotIn("define_subagent", txt)
            self.assertIn("needs_approval", txt)
            self.assertIn("user_confirmed=true", txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
