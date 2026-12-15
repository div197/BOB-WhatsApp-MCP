#!/usr/bin/env python3
"""Murphy's Law chaos & stress suite: corruption, concurrency, tar-slip, dead sidecars, and edge-case media."""

from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tarfile
import tempfile
import threading
import zipfile
import zlib
from types import SimpleNamespace
from unittest.mock import patch

import anyio

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

_TEST_STATE_DIR = tempfile.TemporaryDirectory()
atexit.register(_TEST_STATE_DIR.cleanup)
os.environ.setdefault("BOB_WHATSAPP_HOME", _TEST_STATE_DIR.name)

from bob_whatsapp_mcp import backup, bridge_manager, paths, runtime_control, server, whatsapp  # noqa: E402


def test_corrupt_profile_fails_closed() -> None:
    corrupt_payloads: list[bytes] = [
        b"",
        b"{not valid json",
        b"\xff\xfe\x00broken-utf8",
        b"[]",
        b'"just-a-string"',
        json.dumps({"capabilities": ["read", "write"]}).encode("utf-8"),
        json.dumps({"allowed_recipients": "not-a-list"}).encode("utf-8"),
        json.dumps({"quiet_hours": ["99:99", "07:00"]}).encode("utf-8"),
        json.dumps({"quiet_hours": ["22:00"]}).encode("utf-8"),
        json.dumps({"max_external_mutations_per_day": "unlimited"}).encode("utf-8"),
        json.dumps({"max_external_mutations_per_day": True}).encode("utf-8"),
    ]
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for idx, raw in enumerate(corrupt_payloads):
            state_dir = root / f"corrupt-{idx}"
            state_dir.mkdir()
            (state_dir / "profile.json").write_bytes(raw)
            with patch.dict(
                os.environ,
                {
                    "BOB_WHATSAPP_HOME": str(state_dir),
                    "BOB_WHATSAPP_MIN_SEND_INTERVAL": "not-an-int",
                },
                clear=False,
            ):
                control = runtime_control.RuntimeControl.from_environment()
                assert control.profile.capabilities == {"read": False, "write": False, "destructive": False}, (
                    idx,
                    control.profile.capabilities,
                )
                assert control.profile.require_confirmation is True
                assert control.profile.require_approved_draft_for_messages is True
                allowed_write, _ = control.authorize(
                    tool="send_message",
                    capability="write",
                    confirmed=True,
                    subject="15550001111@s.whatsapp.net",
                    external=True,
                )
                assert not allowed_write
                allowed_read, _ = control.authorize(tool="list_chats", capability="read", confirmed=False)
                assert not allowed_read

        # null require_confirmation / quiet_hours runtime guard must also fail closed
        null_state = root / "null-fields"
        null_state.mkdir()
        (null_state / "profile.json").write_text(
            json.dumps(
                {
                    "require_confirmation": None,
                    "require_approved_draft_for_messages": None,
                    "capabilities": {"read": True, "write": True, "destructive": False},
                    "min_seconds_between_external_sends": "invalid",
                }
            ),
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"BOB_WHATSAPP_HOME": str(null_state)}, clear=False):
            control = runtime_control.RuntimeControl.from_environment()
            assert control.profile.require_confirmation is True
            assert control.profile.require_approved_draft_for_messages is True
            assert control.profile.min_seconds_between_external_sends == 0
            bad_quiet = runtime_control.RuntimeControl(
                replace(control.profile, quiet_hours=("bad", "time")),
                null_state,
            )
            assert bad_quiet._in_quiet_hours() is True


def test_multithread_sqlite_rw_contention_and_snapshots() -> None:
    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory) / "wal-stress"
        profile = runtime_control.OwnerProfile(
            profile_id="stress-owner",
            owner_name="Stress Owner",
            messages_db=str(state / "bridge" / "store" / "messages.db"),
            bridge_api_base_url="http://127.0.0.1:0/api",
            capabilities={"read": True, "write": True, "destructive": False},
        )
        runtime = runtime_control.RuntimeControl(profile, state)
        runtime.initialize()
        drafts = runtime_control.DraftStore(state)

        errors: list[BaseException] = []

        def writer_audit(worker_id: int) -> None:
            try:
                for step in range(15):
                    runtime.record("stress_tool", "read", "authorized", "ok", f"w{worker_id}-{step}")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def writer_drafts(worker_id: int) -> None:
            try:
                for step in range(10):
                    draft = drafts.create(f"1555{worker_id:03d}{step:04d}@s.whatsapp.net", f"msg {worker_id}-{step}")
                    drafts.approve(draft["id"])
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def reader_and_snapshot(worker_id: int) -> None:
            try:
                for step in range(6):
                    with paths.connect_sqlite(paths.sqlite_ro_uri(runtime.control_path), uri=True) as conn:
                        conn.execute("SELECT count(*) FROM audit_events").fetchone()
                    snap = Path(directory) / f"snap-{worker_id}-{step}.db"
                    backup.sqlite_snapshot(runtime.control_path, snap)
                    with paths.connect_sqlite(paths.sqlite_ro_uri(snap), uri=True) as sconn:
                        assert sconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = []
            for idx in range(4):
                futures.append(pool.submit(writer_audit, idx))
            for idx in range(3):
                futures.append(pool.submit(writer_drafts, idx))
            for idx in range(3):
                futures.append(pool.submit(reader_and_snapshot, idx))
            for fut in futures:
                fut.result()

        assert not errors, f"SQLite contention produced errors: {errors}"
        valid, count, _ = runtime.verify_audit()
        assert valid and count == 60, (valid, count)
        assert len(drafts.list()) == 30


def test_stale_crashed_sidecar_recovery() -> None:
    with tempfile.TemporaryDirectory() as directory:
        state = Path(directory) / "crashed-sidecar"
        store_dir = state / "bridge" / "store"
        store_dir.mkdir(parents=True)
        (store_dir / "whatsapp.db").write_bytes(b"synthetic-session")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            dead_port = sock.getsockname()[1]

        # Write corrupt/stale bridge.runtime.json pointing to dead port and non-numeric pid
        (state / "bridge.runtime.json").write_text(
            json.dumps(
                {
                    "api_base_url": f"http://127.0.0.1:{dead_port}/api",
                    "port": "not-a-number",
                    "pid": "not-a-pid",
                }
            ),
            encoding="utf-8",
        )
        assert not backup.bridge_is_running(state)
        assert not bridge_manager.bridge_matches_state(
            f"http://127.0.0.1:{dead_port}/api",
            state,
            None,
            from_runtime_file=True,
        )
        # Non-JSON runtime file must decode safely to None
        (state / "bridge.runtime.json").write_text("{corrupt", encoding="utf-8")
        assert bridge_manager.read_runtime_metadata(state) is None

        # ensure_bridge_running with missing binary after stale metadata must return None cleanly (no crash)
        (state / "bridge.runtime.json").write_text(
            json.dumps({"api_base_url": f"http://127.0.0.1:{dead_port}/api", "port": dead_port, "pid": 999999}),
            encoding="utf-8",
        )
        with patch.object(bridge_manager, "is_session_paired", return_value=True), patch.object(
            bridge_manager, "find_bridge_binary", return_value=None
        ):
            attached = bridge_manager.ensure_bridge_running(
                state,
                configured_url=f"http://127.0.0.1:{dead_port}/api",
                auto_start=True,
            )
            assert attached is None


def test_aes_gcm_tamper_and_tarslip_rejection() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        state = root / "state"
        store = state / "bridge" / "store"
        store.mkdir(parents=True)
        with paths.connect_sqlite(store / "messages.db") as conn:
            conn.execute("CREATE TABLE messages(id TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO messages VALUES ('m1')")
        (store / "whatsapp.db").write_bytes(b"")
        with paths.connect_sqlite(store / "whatsapp.db") as conn:
            conn.execute("CREATE TABLE whatsmeow_device(id TEXT PRIMARY KEY)")

        archive_path = backup.create_backup(
            state_dir=state,
            output=root / "good.tar.bobenc",
            passphrase="murphy-strong-passphrase",
        )

        # 1) Single-byte bit-flip anywhere in AES-GCM payload must fail authentication
        tampered = root / "tampered.tar.bobenc"
        raw = bytearray(archive_path.read_bytes())
        raw[-10] ^= 0xFF
        tampered.write_bytes(bytes(raw))
        try:
            backup.decrypt_and_stage(tampered, root / "stage-tamper", passphrase="murphy-strong-passphrase")
            raise AssertionError("AES-GCM bit-flip must be rejected")
        except Exception:
            pass

        # 2) Craft malicious tar payloads wrapped cleanly in AES-GCM and ensure safe_members/verify_staging blocks every one
        def _pack_malicious_bobenc(out_path: Path, build_fn) -> None:
            tar_file = root / f"{out_path.stem}.tar"
            with tarfile.open(tar_file, "w") as bundle:
                build_fn(bundle)
            backup.encrypt_archive_aes(tar_file, out_path, "murphy-strong-passphrase")

        cases = {
            "posix_dotdot": "../escape.txt",
            "win_backslash": r"runtime\..\escape.txt",
            "win_drive": "C:escape.txt",
        }
        for label, bad_name in cases.items():
            mal_path = root / f"{label}.tar.bobenc"

            def _add_bad(bundle: tarfile.TarFile, member_name: str = bad_name) -> None:
                info = tarfile.TarInfo(name=member_name)
                payload = b"evil"
                info.size = len(payload)
                bundle.addfile(info, io.BytesIO(payload))

            _pack_malicious_bobenc(mal_path, _add_bad)
            dest = root / f"stage-{label}"
            try:
                backup.decrypt_and_stage(mal_path, dest, passphrase="murphy-strong-passphrase")
                raise AssertionError(f"tar-slip case {label} was not rejected")
            except ValueError:
                pass
            assert not (root / "escape.txt").exists()

        # 3) Symlink member rejection
        sym_path = root / "symlink.tar.bobenc"

        def _add_symlink(bundle: tarfile.TarFile) -> None:
            info = tarfile.TarInfo(name="runtime/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            bundle.addfile(info)

        _pack_malicious_bobenc(sym_path, _add_symlink)
        try:
            backup.decrypt_and_stage(sym_path, root / "stage-sym", passphrase="murphy-strong-passphrase")
            raise AssertionError("symlink tar member must be rejected")
        except ValueError:
            pass

        # 4) Manifest path traversal rejection
        manifest_escape = root / "manifest_escape.tar.bobenc"

        def _add_manifest_escape(bundle: tarfile.TarFile) -> None:
            manifest_bytes = json.dumps(
                {"files": [{"name": "../outside.txt", "bytes": 4, "sha256": "0" * 64}]}
            ).encode("utf-8")
            info = tarfile.TarInfo(name="runtime/manifest.json")
            info.size = len(manifest_bytes)
            bundle.addfile(info, io.BytesIO(manifest_bytes))

        _pack_malicious_bobenc(manifest_escape, _add_manifest_escape)
        try:
            backup.decrypt_and_stage(manifest_escape, root / "stage-manifest", passphrase="murphy-strong-passphrase")
            raise AssertionError("manifest traversal must be rejected")
        except ValueError:
            pass


def test_python_fts_punctuation_and_corrupt_media_guards() -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = Path(directory) / "store"
        media_chat_dir = store / "media"
        store.mkdir(parents=True)
        db_path = store / "messages.db"
        with paths.connect_sqlite(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP,
                    is_from_me BOOLEAN, media_type TEXT, filename TEXT,
                    PRIMARY KEY (id, chat_jid)
                );
                CREATE VIRTUAL TABLE messages_fts USING fts5(id, chat_jid, sender, content, timestamp);
                CREATE TRIGGER messages_fts_ai AFTER INSERT ON messages BEGIN
                    INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
                    VALUES (new.rowid, new.id, new.chat_jid, new.sender, new.content, new.timestamp);
                END;
                """
            )
            conn.execute("INSERT INTO chats VALUES ('15550008888@s.whatsapp.net', 'Murphy Chat', '2026-12-03 08:30:00+00:00')")
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                ("M-1", "15550008888@s.whatsapp.net", "15550008888@s.whatsapp.net", "murphy iso older", "2026-12-01T12:00:00Z", "", ""),
            )
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                ("M-2", "15550008888@s.whatsapp.net", "15550008888@s.whatsapp.net", "murphy space newer ---", "2026-12-02 09:00:00+00:00", "", ""),
            )
            conn.execute(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?, 0, 'document', 'broken.pdf')",
                ("M-BAD-PDF", "15550008888@s.whatsapp.net", "15550008888@s.whatsapp.net", "Corrupt PDF +++ 100%", "2026-12-03 08:30:00 +0000 UTC"),
            )

        # Write garbage non-PDF bytes inside store-confined media directory
        import hashlib

        chat_hash = hashlib.sha256(b"15550008888@s.whatsapp.net").hexdigest()[:16]
        msg_hash = hashlib.sha256(b"M-BAD-PDF").hexdigest()[:16]
        chat_media = media_chat_dir / chat_hash
        chat_media.mkdir(parents=True)
        (chat_media / f"media-{msg_hash}.pdf").write_bytes(b"\x00\xffNOT_A_REAL_PDF\x1f\x8b")

        with ExitStack() as stack:
            stack.enter_context(patch.object(whatsapp, "MESSAGES_DB_PATH", str(db_path)))
            stack.enter_context(patch.object(whatsapp, "_try_bridge_read", return_value=(None, None)))

            ok, hits = whatsapp.search_historical_messages("murphy")
            assert ok and [h["id"] for h in hits] == ["M-2", "M-1"], hits

            ok_dash, dash_hits = whatsapp.search_historical_messages("---")
            assert ok_dash and [h["id"] for h in dash_hits] == ["M-2"], dash_hits

            ok_plus, plus_hits = whatsapp.search_historical_messages("+++")
            assert ok_plus and [h["id"] for h in plus_hits] == ["M-BAD-PDF"], plus_hits

            ok_pct, pct_hits = whatsapp.search_historical_messages("%_%")
            assert ok_pct and pct_hits == [], pct_hits

            bad_pdf_res = whatsapp.read_downloaded_media("M-BAD-PDF", "15550008888@s.whatsapp.net")
            assert bad_pdf_res["success"] is True and bad_pdf_res["kind"] == "pdf"
            assert bad_pdf_res["text"] == ""
            assert "note" in bad_pdf_res

            missing_res = whatsapp.read_downloaded_media("M-1", "15550008888@s.whatsapp.net")
            assert missing_res["success"] is False and missing_res["action_required"] == "download_media"


def test_http_pooling_office_pdf_ics_html_and_sse_cursor() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        store = root / "store"
        store.mkdir(parents=True)
        db_path = store / "messages.db"
        chat_jid = "15550004444@s.whatsapp.net"
        chat_hash = hashlib.sha256(chat_jid.encode("utf-8")).hexdigest()[:16]
        chat_media = store / "media" / chat_hash
        chat_media.mkdir(parents=True)

        with paths.connect_sqlite(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
                CREATE TABLE messages (
                    id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP,
                    is_from_me BOOLEAN, media_type TEXT, filename TEXT,
                    PRIMARY KEY (id, chat_jid)
                );
                """
            )
            docs = [
                ("DOC-PDF", "invoice.pdf"),
                ("DOC-DOCX", "contract.docx"),
                ("DOC-XLSX", "budget.xlsx"),
                ("DOC-PPTX", "deck.pptx"),
                ("DOC-HTML", "notice.html"),
                ("DOC-ICS", "meeting.ics"),
                ("DOC-XXE", "evil.docx"),
            ]
            for msg_id, fname in docs:
                conn.execute(
                    "INSERT INTO messages VALUES (?, ?, ?, '', '2026-12-10 10:00:00+00:00', 0, 'document', ?)",
                    (msg_id, chat_jid, chat_jid, fname),
                )

        def _write_media(msg_id: str, ext: str, payload: bytes) -> None:
            mhash = hashlib.sha256(msg_id.encode("utf-8")).hexdigest()[:16]
            (chat_media / f"media-{mhash}{ext}").write_bytes(payload)

        # 1) Compressed UTF-16BE PDF (/FlateDecode)
        compressed_stream = zlib.compress(b"BT (\xfe\xff\x00I\x00n\x00v\x00o\x00i\x00c\x00e\x00 \x009\x009) Tj ET")
        _write_media("DOC-PDF", ".pdf", b"%PDF-1.4\n1 0 obj <<>> stream\n" + compressed_stream + b"\nendstream\n%%EOF")

        # 2) .docx
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", '<w:document xmlns:w="http://x"><w:body><w:p><w:r><w:t>Master Agreement Signed</w:t></w:r></w:p></w:body></w:document>')
        _write_media("DOC-DOCX", ".docx", buf.getvalue())

        # 3) .xlsx
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/sharedStrings.xml", '<sst xmlns="http://x"><si><t>Quarter</t></si><si><t>Revenue</t></si></sst>')
            zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://x"><sheetData><row r="1"><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row><row r="2"><c><v>42000</v></c></row></sheetData></worksheet>')
        _write_media("DOC-XLSX", ".xlsx", buf.getvalue())

        # 4) .pptx
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("ppt/slides/slide2.xml", '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>Second Slide Summary</a:t></p:sld>')
            zf.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="http://p" xmlns:a="http://a"><a:t>First Slide Cover</a:t></p:sld>')
        _write_media("DOC-PPTX", ".pptx", buf.getvalue())

        # 5) .html (strips script/style)
        _write_media("DOC-HTML", ".html", b"<html><head><style>body{}</style><script>alert(1)</script></head><body><h1>Invoice Paid</h1><p>Receipt #77</p></body></html>")

        # 6) .ics with folded lines
        _write_media(
            "DOC-ICS",
            ".ics",
            b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Architecture \r\n Review\r\nDTSTART:20261215T100000Z\r\nLOCATION:Zoom Room\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
        )

        # 7) .docx containing <!ENTITY bomb must fail safely without crashing
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", '<!DOCTYPE lolz [<!ENTITY lol "lol">]><w:document/>')
        _write_media("DOC-XXE", ".docx", buf.getvalue())

        with ExitStack() as stack:
            stack.enter_context(patch.object(whatsapp, "MESSAGES_DB_PATH", str(db_path)))
            pdf_res = whatsapp.read_downloaded_media("DOC-PDF", chat_jid)
            assert pdf_res["kind"] == "pdf" and "Invoice 99" in pdf_res["text"], pdf_res

            docx_res = whatsapp.read_downloaded_media("DOC-DOCX", chat_jid)
            assert docx_res["kind"] == "document" and "Master Agreement Signed" in docx_res["text"], docx_res

            xlsx_res = whatsapp.read_downloaded_media("DOC-XLSX", chat_jid)
            assert xlsx_res["kind"] == "spreadsheet" and "Quarter | Revenue" in xlsx_res["text"] and "42000" in xlsx_res["text"], xlsx_res

            pptx_res = whatsapp.read_downloaded_media("DOC-PPTX", chat_jid)
            assert pptx_res["kind"] == "presentation"
            assert pptx_res["text"].find("[Slide 1]") < pptx_res["text"].find("[Slide 2]"), pptx_res

            html_res = whatsapp.read_downloaded_media("DOC-HTML", chat_jid)
            assert html_res["kind"] == "html" and "Invoice Paid" in html_res["text"] and "alert" not in html_res["text"], html_res

            ics_res = whatsapp.read_downloaded_media("DOC-ICS", chat_jid)
            assert ics_res["kind"] == "calendar" and "Architecture Review" in ics_res["text"] and "Zoom Room" in ics_res["text"], ics_res

            xxe_res = whatsapp.read_downloaded_media("DOC-XXE", chat_jid)
            assert xxe_res["success"] is True and xxe_res["text"] == "" and "note" in xxe_res, xxe_res

        # Verify persistent TCP Session pooling + clean teardown and SSE Last-Event-ID cursor propagation
        seen_last_ids: list[str] = []
        request_count = 0

        class _PoolSSEHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                nonlocal request_count
                if self.path.startswith("/api/reads/ping"):
                    request_count += 1
                    payload = json.dumps({"success": True, "count": request_count}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == "/api/events/stream":
                    seen_last_ids.append(self.headers.get("Last-Event-ID", ""))
                    if len(seen_last_ids) == 1:
                        body = b'id: 41\nevent: message\ndata: {"sequence":41,"event_kind":"message","message_id":"M1","chat_jid":"1555@s.whatsapp.net"}\n\n'
                    else:
                        body = b'id: 42\nevent: message\ndata: {"sequence":42,"event_kind":"message","message_id":"M2","chat_jid":"1555@s.whatsapp.net"}\n\n'
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def log_message(self, *args: object) -> None:
                return

        http_srv = ThreadingHTTPServer(("127.0.0.1", 0), _PoolSSEHandler)
        srv_thread = threading.Thread(target=http_srv.serve_forever, daemon=True)
        srv_thread.start()
        try:
            base_url = f"http://127.0.0.1:{http_srv.server_address[1]}/api"
            with patch.object(whatsapp, "WHATSAPP_API_BASE_URL", base_url), patch.object(whatsapp, "WHATSAPP_BRIDGE_UDS", ""):
                whatsapp.reset_bridge_http_clients()
                r1 = whatsapp._bridge_http_request("GET", "reads/ping", headers={})
                r2 = whatsapp._bridge_http_request("GET", "reads/ping", headers={})
                assert r1.json()["count"] == 1 and r2.json()["count"] == 2
                assert whatsapp._TCP_SESSION is not None
                whatsapp.reset_bridge_http_clients()
                assert whatsapp._TCP_SESSION is None

            cursor: dict[str, str] = {}
            anyio.run(lambda: server._watch_bridge_events_sse(base_url, "", cursor=cursor))
            assert cursor.get("last_event_id") == "41"
            anyio.run(lambda: server._watch_bridge_events_sse(base_url, "", cursor=cursor))
            assert cursor.get("last_event_id") == "42"
            assert seen_last_ids == ["", "41"], seen_last_ids

            prompts = anyio.run(server.mcp.list_prompts)
            prompt_names = {p.name for p in prompts}
            assert {"review_whatsapp_context", "operate_conversation_agent", "triage_pending_replies", "audit_whatsapp_health"} <= prompt_names, prompt_names
        finally:
            http_srv.shutdown()
            http_srv.server_close()


def test_resilience_regressions_backup_whisper_completion_and_timestamps() -> None:
    from bob_whatsapp_mcp import importers, secrets_store

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        # 1. Valid non-dict JSON in profile.json must fail closed without UnboundLocalError
        (root / "profile.json").write_text("[]", encoding="utf-8")
        assert backup.bridge_is_running(root) is False

        # 2. _transcribe_audio_offline checks resolve_system_binary and falls back cleanly from unconfigured whisper-cli
        audio_sample = root / "voice.ogg"
        audio_sample.write_bytes(b"OggS\x00\x02" + b"\x00" * 64)

        def fake_resolve(tool: str) -> str | None:
            if tool == "whisper-cli":
                return "/opt/homebrew/bin/whisper-cli"
            if tool == "mlx_whisper":
                return "/opt/homebrew/bin/mlx_whisper"
            return None

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if cmd[0].endswith("mlx_whisper"):
                out_dir = Path(cmd[cmd.index("--output-dir") + 1])
                (out_dir / "voice.txt").write_text("Krishna offline transcription", encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="")
            return SimpleNamespace(returncode=1, stdout="")

        with patch.object(whatsapp, "resolve_system_binary", side_effect=fake_resolve), patch.object(
            whatsapp.subprocess, "run", side_effect=fake_run
        ), patch.dict(os.environ, {"BOB_WHATSAPP_WHISPER_MODEL": ""}):
            text, backend = whatsapp._transcribe_audio_offline(audio_sample, 500)
            assert text == "Krishna offline transcription" and backend == "mlx_whisper"

        # 3. Linux _native_secret_exists uses _linux_dbus_address() even when DBUS_SESSION_BUS_ADDRESS env is unset
        with patch.object(secrets_store, "_linux_dbus_address", return_value="unix:path=/run/user/1000/bus"), patch.object(
            secrets_store.shutil, "which", return_value="/usr/bin/secret-tool"
        ), patch.object(
            secrets_store.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="tok")
        ) as mock_run, patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": ""}):
            assert secrets_store._native_secret_exists(root, "bridge.token", "linux_secret_service") is True
            assert mock_run.call_args.kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"

        # 4. importers._timestamp_sort_key compares mixed ISO-T vs SQLite-space chronologically
        t_space = "2026-12-15 08:00:00"
        t_iso = "2026-12-14T23:00:00Z"
        assert importers._timestamp_sort_key(t_space) > importers._timestamp_sort_key(t_iso)

        # 5. handle_completion fails closed when read capability is False
        with patch.dict(server.RUNTIME.profile.capabilities, {"read": False}):
            comp = anyio.run(
                lambda: server.handle_completion(
                    None, SimpleNamespace(name="chat_jid", value="1555"), None
                )
            )
            assert comp.values == []

        # 6. search_contacts handles formatted international phones and literal LIKE wildcards safely
        db_file = root / "contacts.db"
        with paths.connect_sqlite(db_file) as conn:
            conn.execute("CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TEXT)")
            conn.execute("CREATE TABLE contact_identities (canonical_jid TEXT, alias_jid TEXT, identity_kind TEXT, display_label TEXT, updated_at TEXT)")
            conn.execute("INSERT INTO chats VALUES ('919876543210@s.whatsapp.net', 'Aarav', '2026-12-15 08:00:00')")
            conn.execute("INSERT INTO chats VALUES ('15550001111@s.whatsapp.net', 'alice_dev 100%', '2026-12-15 08:00:00')")
            conn.execute("INSERT INTO chats VALUES ('15550002222@s.whatsapp.net', 'aliceXdev', '2026-12-15 08:00:00')")
        with patch.object(whatsapp, "MESSAGES_DB_PATH", str(db_file)), patch.object(
            whatsapp, "WHATSAPP_READ_VIA_BRIDGE", False
        ), patch.object(whatsapp, "WHATSAPP_BRIDGE_UDS", ""):
            by_phone = whatsapp.search_contacts("+91 98765-43210")
            assert [c.jid for c in by_phone] == ["919876543210@s.whatsapp.net"], by_phone
            by_underscore = whatsapp.search_contacts("alice_dev")
            assert [c.jid for c in by_underscore] == ["15550001111@s.whatsapp.net"], by_underscore


def main() -> int:
    test_corrupt_profile_fails_closed()
    test_multithread_sqlite_rw_contention_and_snapshots()
    test_stale_crashed_sidecar_recovery()
    test_aes_gcm_tamper_and_tarslip_rejection()
    test_python_fts_punctuation_and_corrupt_media_guards()
    test_http_pooling_office_pdf_ics_html_and_sse_cursor()
    test_resilience_regressions_backup_whisper_completion_and_timestamps()
    print("PASS: Murphy's Law chaos & stress suite (fail-closed profiles, SQLite contention, crashed sidecar, tamper/tar-slip, FTS/media edge cases, pooling, SSE cursor)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
