package main

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"sync"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
)

// gapFillMaxRequests bounds on-demand history requests per process start.
const gapFillMaxRequests = 20

// gapFillMinGap is the silence inside a chat that is treated as a possible hole.
const gapFillMinGap = 7 * 24 * time.Hour

var gapFillOnce sync.Once

// isUnresolvedChatName reports whether a stored chat name is only an identifier.
func isUnresolvedChatName(name string, jid types.JID) bool {
	name = strings.TrimSpace(name)
	if name == "" || name == jid.User || name == jid.String() {
		return true
	}
	return strings.Trim(name, "+0123456789 ") == ""
}

// contactDisplayName returns the highest-signal human name from a whatsmeow ContactInfo.
func contactDisplayName(contact types.ContactInfo) string {
	for _, name := range []string{contact.FullName, contact.FirstName, contact.BusinessName, contact.PushName} {
		if cleaned := strings.TrimSpace(name); cleaned != "" {
			return cleaned
		}
	}
	return ""
}

// resolveContactName looks a direct-chat JID up in the contact store, following
// the LID -> phone-number mapping when the LID itself has no contact entry.
func resolveContactName(ctx context.Context, client *whatsmeow.Client, jid types.JID) string {
	if client == nil || client.Store == nil || client.Store.Contacts == nil {
		return ""
	}
	candidates := []types.JID{jid}
	if jid.Server == types.HiddenUserServer && client.Store.LIDs != nil {
		if pn, err := client.Store.LIDs.GetPNForLID(ctx, jid); err == nil && !pn.IsEmpty() {
			candidates = append(candidates, pn)
		}
	}
	for _, candidate := range candidates {
		contact, err := client.Store.Contacts.GetContact(ctx, candidate)
		if err != nil || !contact.Found {
			continue
		}
		if name := contactDisplayName(contact); name != "" {
			return name
		}
	}
	return ""
}

// syncAddressBookContacts indexes all known phonebook contacts from whatsmeow_contacts
// into contact_identities so saved contacts are immediately searchable even without prior chats.
func syncAddressBookContacts(client *whatsmeow.Client, messageStore *MessageStore, logger waLog.Logger) int {
	if client == nil || client.Store == nil || client.Store.Contacts == nil || messageStore == nil || messageStore.db == nil {
		return 0
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	contacts, err := client.Store.Contacts.GetAllContacts(ctx)
	if err != nil {
		logger.Warnf("Failed to load phonebook contacts: %v", err)
		return 0
	}
	indexed := 0
	for jid, info := range contacts {
		if jid.IsEmpty() || jid.Server == types.GroupServer || jid.Server == types.BroadcastServer || jid.Server == types.NewsletterServer {
			continue
		}
		label := contactDisplayName(info)
		if label == "" {
			continue
		}
		canon := canonicalUserJID(ctx, client, jid, types.EmptyJID)
		canonStr := normalizeNonADJIDString(canon)
		rawStr := normalizeNonADJIDString(jid)
		if canonStr == "" {
			continue
		}
		if err := messageStore.upsertContactIdentity(canonStr, canonStr, classifyIdentityKind(canonStr), label); err == nil {
			indexed++
		}
		if rawStr != "" && rawStr != canonStr {
			_ = messageStore.upsertContactIdentity(canonStr, rawStr, classifyIdentityKind(rawStr), label)
		}
	}
	_ = messageStore.recordBridgeEvent("address_book_synced", fmt.Sprintf("count=%d", indexed))
	return indexed
}

// resolveUnnamedChats upgrades direct chats whose stored name is only a number.
func resolveUnnamedChats(client *whatsmeow.Client, messageStore *MessageStore, logger waLog.Logger) int {
	rows, err := messageStore.db.Query(`SELECT jid, COALESCE(name, '') FROM chats
		WHERE jid NOT LIKE '%@g.us' AND jid NOT LIKE '%@broadcast' AND jid NOT LIKE '%@newsletter'`)
	if err != nil {
		logger.Warnf("Failed to list chats for name resolution: %v", err)
		return 0
	}
	type pending struct{ jid, name string }
	var updates []pending
	for rows.Next() {
		var rawJID, name string
		if rows.Scan(&rawJID, &name) != nil {
			continue
		}
		jid, err := types.ParseJID(rawJID)
		if err != nil || !isUnresolvedChatName(name, jid) {
			continue
		}
		lookupCtx, lookupCancel := context.WithTimeout(context.Background(), 10*time.Second)
		resolved := resolveContactName(lookupCtx, client, jid)
		lookupCancel()
		if resolved != "" {
			updates = append(updates, pending{rawJID, resolved})
		}
	}
	rows.Close()
	for _, update := range updates {
		if _, err := messageStore.db.Exec(`UPDATE chats SET name = ? WHERE jid = ?`, update.name, update.jid); err != nil {
			logger.Warnf("Failed to store resolved chat name: %v", err)
		}
	}
	_ = messageStore.recordBridgeEvent("chat_names_resolved", fmt.Sprintf("count=%d", len(updates)))
	return len(updates)
}

type gapAnchor struct {
	chatJID  string
	id       string
	isFromMe bool
}

// findGapAnchors returns, newest first, the first stored message after each
// silence longer than gapFillMinGap that has not already been requested.
func findGapAnchors(messageStore *MessageStore, limit int) ([]gapAnchor, error) {
	rows, err := messageStore.db.Query(`
		SELECT candidate.chat_jid, candidate.id, candidate.is_from_me FROM (
			SELECT chat_jid, id, is_from_me, timestamp,
				LAG(timestamp) OVER (PARTITION BY chat_jid ORDER BY substr(timestamp, 1, 19)) AS previous
			FROM messages
			WHERE chat_jid NOT LIKE '%@broadcast' AND chat_jid NOT LIKE '%@newsletter' AND id NOT LIKE 'EXPORT_%'
		) AS candidate
		WHERE candidate.previous IS NOT NULL
			AND (julianday(substr(candidate.timestamp, 1, 19)) - julianday(substr(candidate.previous, 1, 19))) * 86400 > ?
			AND NOT EXISTS (SELECT 1 FROM bridge_events AS requested
				WHERE requested.event_type = 'gap_fill_requested' AND requested.detail = candidate.chat_jid || '|' || candidate.id)
		ORDER BY substr(candidate.timestamp, 1, 19) DESC
		LIMIT ?`, gapFillMinGap.Seconds(), limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var anchors []gapAnchor
	for rows.Next() {
		var anchor gapAnchor
		if err := rows.Scan(&anchor.chatJID, &anchor.id, &anchor.isFromMe); err == nil {
			anchors = append(anchors, anchor)
		}
	}
	return anchors, rows.Err()
}

// requestGapFill asks the primary phone for the messages before each gap anchor.
// Replies arrive as ON_DEMAND history sync and go through handleHistorySync.
func requestGapFill(client *whatsmeow.Client, messageStore *MessageStore, logger waLog.Logger, limit int) int {
	anchors, err := findGapAnchors(messageStore, limit)
	if err != nil {
		logger.Warnf("Failed to find history gaps: %v", err)
		return 0
	}
	requested := 0
	for _, anchor := range anchors {
		if !client.IsConnected() || !client.IsLoggedIn() {
			break
		}
		chatJID, err := types.ParseJID(anchor.chatJID)
		if err != nil {
			continue
		}
		lastKnown := &types.MessageInfo{
			MessageSource: types.MessageSource{Chat: chatJID, Sender: chatJID, IsFromMe: anchor.isFromMe},
			ID:            anchor.id,
		}
		gapCtx, gapCancel := context.WithTimeout(context.Background(), 15*time.Second)
		_, err = client.SendPeerMessage(gapCtx, client.BuildHistorySyncRequest(lastKnown, 50))
		gapCancel()
		if err != nil {
			logger.Warnf("Gap-fill request failed: %v", err)
			continue
		}
		_ = messageStore.recordBridgeEvent("gap_fill_requested", anchor.chatJID+"|"+anchor.id)
		requested++
		time.Sleep(3 * time.Second)
	}
	return requested
}

// canonicalUserJID maps a direct-chat LID to its phone-number JID so one person
// keeps one chat row; anything without a known mapping is returned unchanged.
func canonicalUserJID(ctx context.Context, client *whatsmeow.Client, jid, alt types.JID) types.JID {
	if jid.Server != types.HiddenUserServer {
		return jid
	}
	if alt.Server == types.DefaultUserServer {
		return alt.ToNonAD()
	}
	if client != nil && client.Store != nil && client.Store.LIDs != nil {
		if pn, err := client.Store.LIDs.GetPNForLID(ctx, jid.ToNonAD()); err == nil && !pn.IsEmpty() {
			return pn.ToNonAD()
		}
	}
	return jid
}

// canonicalizeMessageSource rewrites direct-chat LIDs in place before storage.
func canonicalizeMessageSource(ctx context.Context, client *whatsmeow.Client, source *types.MessageSource) {
	if source == nil || source.IsGroup || source.Chat.Server == types.BroadcastServer {
		return
	}
	chatAlt := source.SenderAlt
	if source.IsFromMe {
		chatAlt = source.RecipientAlt
	}
	source.Chat = canonicalUserJID(ctx, client, source.Chat, chatAlt)
	if source.Sender.Server == types.HiddenUserServer {
		device := source.Sender.Device
		canonical := canonicalUserJID(ctx, client, source.Sender, source.SenderAlt)
		if canonical.Server == types.DefaultUserServer {
			canonical.Device = device
		}
		source.Sender = canonical
	}
}

// canonicalizeHistorySync rewrites direct-chat conversation IDs that are LIDs.
func canonicalizeHistorySync(ctx context.Context, client *whatsmeow.Client, historySync *events.HistorySync) {
	if historySync == nil || historySync.Data == nil {
		return
	}
	for _, conversation := range historySync.Data.Conversations {
		if conversation == nil || conversation.ID == nil {
			continue
		}
		jid, err := types.ParseJID(*conversation.ID)
		if err != nil || jid.Server != types.HiddenUserServer {
			continue
		}
		if canonical := canonicalUserJID(ctx, client, jid, types.EmptyJID); canonical.Server == types.DefaultUserServer {
			id := canonical.String()
			conversation.ID = &id
		}
	}
}

// searchTriggers keep messages_fts in step with messages. They are only
// installed when this binary's SQLite has FTS5: a trigger touching an FTS5
// table makes every message INSERT fail on a build without it.
var searchTriggers = []string{
	`CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages
	 WHEN new.content IS NOT NULL AND new.content <> '' BEGIN
		INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
		VALUES (new.rowid, new.id, new.chat_jid, new.sender, new.content, new.timestamp);
	END`,
	`CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
		DELETE FROM messages_fts WHERE rowid = old.rowid;
	END`,
	`CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE OF content, sender, timestamp, chat_jid ON messages BEGIN
		DELETE FROM messages_fts WHERE rowid = old.rowid;
		INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
		SELECT new.rowid, new.id, new.chat_jid, new.sender, new.content, new.timestamp
		WHERE new.content IS NOT NULL AND new.content <> '';
	END`,
}

func sqliteHasFTS5(db *sql.DB) bool {
	var enabled int
	return db.QueryRow(`SELECT sqlite_compileoption_used('ENABLE_FTS5')`).Scan(&enabled) == nil && enabled == 1
}

// ensureSearchIndex creates and back-fills messages_fts on FTS5 builds, and on
// any other build removes the sync triggers so message storage cannot fail.
func ensureSearchIndex(db *sql.DB) error {
	if !sqliteHasFTS5(db) {
		for _, name := range []string{"messages_fts_ai", "messages_fts_ad", "messages_fts_au"} {
			if _, err := db.Exec(`DROP TRIGGER IF EXISTS ` + name); err != nil {
				return err
			}
		}
		fmt.Println("WARNING: bridge built without sqlite_fts5; search index is not maintained (build with -tags sqlite_fts5)")
		return nil
	}
	tx, err := db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	statements := append([]string{
		`CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(id, chat_jid, sender, content, timestamp)`,
		// Catch up rows written while no trigger was active, and drop orphans.
		`DELETE FROM messages_fts WHERE rowid NOT IN (SELECT rowid FROM messages)`,
		`INSERT INTO messages_fts(rowid, id, chat_jid, sender, content, timestamp)
		 SELECT rowid, id, chat_jid, sender, content, timestamp FROM messages
		 WHERE content IS NOT NULL AND content <> '' AND rowid NOT IN (SELECT rowid FROM messages_fts)`,
	}, searchTriggers...)
	for _, statement := range statements {
		if _, err := tx.Exec(statement); err != nil {
			return err
		}
	}
	return tx.Commit()
}

// storageHealth makes silent storage failure visible in /api/status: the
// WhatsApp link can be healthy while every message fails to persist.
type storageHealth struct {
	mu            sync.Mutex
	failures      int
	lastError     string
	lastFailureAt time.Time
	lastStoredAt  time.Time
	lastRecorded  time.Time
}

var storeHealth storageHealth

func (h *storageHealth) stored() {
	h.mu.Lock()
	h.lastStoredAt = time.Now()
	h.mu.Unlock()
}

// failed counts a storage failure and records at most one bridge event per minute.
func (h *storageHealth) failed(messageStore *MessageStore, err error) {
	h.mu.Lock()
	h.failures++
	h.lastError = err.Error()
	h.lastFailureAt = time.Now()
	record := time.Since(h.lastRecorded) > time.Minute
	if record {
		h.lastRecorded = h.lastFailureAt
	}
	failures := h.failures
	h.mu.Unlock()
	if record && messageStore != nil {
		_ = messageStore.recordBridgeEvent("store_failed", fmt.Sprintf("failures=%d error=%s", failures, err.Error()))
	}
}

func (h *storageHealth) snapshot() map[string]interface{} {
	h.mu.Lock()
	defer h.mu.Unlock()
	healthy := h.failures == 0 || h.lastStoredAt.After(h.lastFailureAt)
	snapshot := map[string]interface{}{"healthy": healthy, "failures_since_start": h.failures}
	if !h.lastStoredAt.IsZero() {
		snapshot["last_stored_at"] = h.lastStoredAt.Format(time.RFC3339)
	}
	if h.failures > 0 {
		snapshot["last_error"] = h.lastError
		snapshot["last_failure_at"] = h.lastFailureAt.Format(time.RFC3339)
	}
	return snapshot
}
