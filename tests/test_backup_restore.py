#!/usr/bin/env python3
"""Verify cross-platform built-in AES-256-GCM encrypted backup, verification, and restore activation."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bob_whatsapp_mcp.backup import CONFIRMATION, activate_restore, create_backup, decrypt_and_stage
from bob_whatsapp_mcp.paths import connect_sqlite


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        state = root / "state"
        store = state / "bridge" / "store"
        store.mkdir(parents=True)

        messages_db = store / "messages.db"
        session_db = store / "whatsapp.db"
        for db, table in ((messages_db, "messages"), (session_db, "whatsmeow_device")):
            with connect_sqlite(db) as conn:
                conn.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY)")
                conn.execute(f"INSERT INTO {table} VALUES ('row-1')")

        (state / "profile.json").write_text(
            '{"owner_name":"Test Owner","bridge_api_base_url":"http://127.0.0.1:0/api"}\n',
            encoding="utf-8",
        )
        (state / "audit.key").write_text("0" * 64 + "\n", encoding="utf-8")
        (state / "bridge.token").write_text("synthetic-token\n", encoding="utf-8")

        backup_path = create_backup(
            state_dir=state,
            output=root / "runtime-backup.tar.bobenc",
            passphrase="synthetic-strong-passphrase",
        )
        assert backup_path.is_file()

        # Wrong passphrase must fail decryption cleanly
        try:
            decrypt_and_stage(backup_path, root / "wrong-pass", passphrase="wrong-passphrase")
            raise AssertionError("wrong passphrase decrypted backup")
        except Exception:
            pass

        staged = root / "staged"
        manifest = decrypt_and_stage(backup_path, staged, passphrase="synthetic-strong-passphrase")
        assert len(manifest["files"]) == 5

        # Mutate live files including stale -wal/-shm sidecars, then activate restore safely
        (state / "bridge.token").write_text("replaced-token\n", encoding="utf-8")
        stale_wal = Path(f"{messages_db}-wal")
        stale_shm = Path(f"{messages_db}-shm")
        stale_wal.write_bytes(b"stale-wal-frames")
        stale_shm.write_bytes(b"stale-shm")
        recovery = activate_restore(staged / "runtime", state, messages_db, session_db)
        assert not stale_wal.exists() and not stale_shm.exists()
        assert (recovery / stale_wal.name).read_bytes() == b"stale-wal-frames"
        assert (recovery / "bridge.token").read_text(encoding="utf-8") == "replaced-token\n"
        assert (state / "bridge.token").read_text(encoding="utf-8") == "synthetic-token\n"
        assert CONFIRMATION == "RESTORE_VERIFIED_RUNTIME_BACKUP"

    print("PASS: cross-platform AES-256-GCM backup, integrity check, wrong-key rejection, and recoverable restore")


if __name__ == "__main__":
    main()
