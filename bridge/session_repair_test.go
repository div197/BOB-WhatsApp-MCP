package main

import (
	"database/sql"
	"errors"
	"testing"
	"time"

	"go.mau.fi/whatsmeow/types"
)

func TestIsUnresolvedChatName(t *testing.T) {
	lid := types.NewJID("100000000000003", types.HiddenUserServer)
	cases := map[string]bool{"": true, "100000000000003": true, "100000000000003@lid": true, "+1 555 0100": true, "Vikram": false, "Ram 2": false}
	for name, want := range cases {
		if got := isUnresolvedChatName(name, lid); got != want {
			t.Errorf("isUnresolvedChatName(%q) = %v, want %v", name, got, want)
		}
	}
}

func TestFindGapAnchorsSkipsRequestedAndExports(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("gap-anchor-test", false))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	_, err = db.Exec(`
		CREATE TABLE messages(id TEXT, chat_jid TEXT, timestamp TIMESTAMP, is_from_me BOOLEAN);
		CREATE TABLE bridge_events(id INTEGER PRIMARY KEY, event_type TEXT, detail TEXT, occurred_at TEXT DEFAULT CURRENT_TIMESTAMP);
		INSERT INTO messages VALUES
			('a1', 'a@s.whatsapp.net', '2025-08-20 10:00:00', 0),
			('a2', 'a@s.whatsapp.net', '2025-10-02 10:00:00+05:30', 1),
			('a3', 'a@s.whatsapp.net', '2025-10-03 10:00:00+05:30', 0),
			('b1', 'b@s.whatsapp.net', '2025-01-01 10:00:00', 0),
			('b2', 'b@s.whatsapp.net', '2025-03-01 10:00:00', 0),
			('c1', 'c@s.whatsapp.net', '2025-01-01 10:00:00', 0),
			('EXPORT_c', 'c@s.whatsapp.net', '2025-06-01 10:00:00+05:30', 0),
			('s1', 'status@broadcast', '2025-01-01 10:00:00', 0),
			('s2', 'status@broadcast', '2025-06-01 10:00:00', 0);
		INSERT INTO bridge_events(event_type, detail) VALUES ('gap_fill_requested', 'b@s.whatsapp.net|b2');
	`)
	if err != nil {
		t.Fatal(err)
	}
	anchors, err := findGapAnchors(&MessageStore{db: db}, 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(anchors) != 1 || anchors[0].id != "a2" || !anchors[0].isFromMe {
		t.Fatalf("anchors = %+v, want only a2 (from me)", anchors)
	}
}

func TestCanonicalizeMessageSourceUsesAltPhoneJID(t *testing.T) {
	lid := types.NewJID("100000000000001", types.HiddenUserServer)
	pn := types.NewJID("10000000002", types.DefaultUserServer)
	incoming := types.MessageSource{Chat: lid, Sender: lid, SenderAlt: pn}
	canonicalizeMessageSource(t.Context(), nil, &incoming)
	if incoming.Chat != pn || incoming.Sender != pn {
		t.Fatalf("incoming = chat %s sender %s, want %s", incoming.Chat, incoming.Sender, pn)
	}
	outgoing := types.MessageSource{Chat: lid, Sender: types.NewJID("1", types.HiddenUserServer), IsFromMe: true, RecipientAlt: pn}
	canonicalizeMessageSource(t.Context(), nil, &outgoing)
	if outgoing.Chat != pn {
		t.Fatalf("outgoing chat = %s, want %s", outgoing.Chat, pn)
	}
	group := types.MessageSource{Chat: types.NewJID("1203", types.GroupServer), Sender: lid, SenderAlt: pn, IsGroup: true}
	canonicalizeMessageSource(t.Context(), nil, &group)
	if group.Sender != lid {
		t.Fatalf("group sender rewritten to %s", group.Sender)
	}
	unmapped := types.MessageSource{Chat: lid, Sender: lid}
	canonicalizeMessageSource(t.Context(), nil, &unmapped)
	if unmapped.Chat != lid {
		t.Fatalf("unmapped chat rewritten to %s", unmapped.Chat)
	}
}

func TestSearchIndexKeepsMessagesStorable(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("search-index-test", false))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	if _, err := db.Exec(`CREATE TABLE messages(id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT)`); err != nil {
		t.Fatal(err)
	}
	if !sqliteHasFTS5(db) {
		t.Fatal("bridge must be built with -tags sqlite_fts5")
	}
	if _, err := db.Exec(`INSERT INTO messages VALUES ('old', 'a@s.whatsapp.net', 'a', 'stored before index', 't')`); err != nil {
		t.Fatal(err)
	}
	if err := ensureSearchIndex(db); err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO messages VALUES ('new', 'a@s.whatsapp.net', 'a', 'arrives later', 't')`); err != nil {
		t.Fatalf("message insert failed with search index installed: %v", err)
	}
	var hits int
	if err := db.QueryRow(`SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'stored OR arrives'`).Scan(&hits); err != nil || hits != 2 {
		t.Fatalf("search hits = %d (%v), want 2", hits, err)
	}
}

func TestStorageHealthReportsFailureUntilNextStore(t *testing.T) {
	var health storageHealth
	if !health.snapshot()["healthy"].(bool) {
		t.Fatal("fresh health should be healthy")
	}
	health.failed(nil, errors.New("no such module: fts5"))
	snapshot := health.snapshot()
	if snapshot["healthy"].(bool) || snapshot["failures_since_start"].(int) != 1 || snapshot["last_error"] != "no such module: fts5" {
		t.Fatalf("after failure: %+v", snapshot)
	}
	time.Sleep(time.Millisecond)
	health.stored()
	if !health.snapshot()["healthy"].(bool) {
		t.Fatal("a later successful store should clear unhealthy")
	}
}
