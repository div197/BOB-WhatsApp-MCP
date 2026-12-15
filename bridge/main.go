package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"database/sql"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"math/rand"
	"net"
	"net/http"
	urlpkg "net/url"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/mattn/go-isatty"
	"github.com/mdp/qrterminal"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/appstate"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

const messageSchemaVersion = 2

// Message represents a chat message for our client
type Message struct {
	Time      time.Time
	Sender    string
	Content   string
	IsFromMe  bool
	MediaType string
	Filename  string
}

type MessageSemantics struct {
	Kind            string
	PayloadJSON     string
	SearchText      string
	QuotedMessageID string
	QuotedSenderJID string
	IsForwarded     bool
	ForwardingScore uint32
}

func unwrapWhatsAppMessage(msg *waProto.Message) (inner *waProto.Message, isEphemeral, isViewOnce bool) {
	current := msg
	for depth := 0; depth < 6 && current != nil; depth++ {
		switch {
		case current.GetEphemeralMessage() != nil && current.GetEphemeralMessage().GetMessage() != nil:
			isEphemeral = true
			current = current.GetEphemeralMessage().GetMessage()
		case current.GetViewOnceMessage() != nil && current.GetViewOnceMessage().GetMessage() != nil:
			isViewOnce = true
			current = current.GetViewOnceMessage().GetMessage()
		case current.GetViewOnceMessageV2() != nil && current.GetViewOnceMessageV2().GetMessage() != nil:
			isViewOnce = true
			current = current.GetViewOnceMessageV2().GetMessage()
		case current.GetViewOnceMessageV2Extension() != nil && current.GetViewOnceMessageV2Extension().GetMessage() != nil:
			isViewOnce = true
			current = current.GetViewOnceMessageV2Extension().GetMessage()
		case current.GetDocumentWithCaptionMessage() != nil && current.GetDocumentWithCaptionMessage().GetMessage() != nil:
			current = current.GetDocumentWithCaptionMessage().GetMessage()
		case current.GetLottieStickerMessage() != nil && current.GetLottieStickerMessage().GetMessage() != nil:
			current = current.GetLottieStickerMessage().GetMessage()
		default:
			return current, isEphemeral, isViewOnce
		}
	}
	return current, isEphemeral, isViewOnce
}

func messageContextInfo(msg *waProto.Message) *waProto.ContextInfo {
	msg, _, _ = unwrapWhatsAppMessage(msg)
	if msg == nil {
		return nil
	}
	switch {
	case msg.GetExtendedTextMessage() != nil:
		return msg.GetExtendedTextMessage().GetContextInfo()
	case msg.GetImageMessage() != nil:
		return msg.GetImageMessage().GetContextInfo()
	case msg.GetVideoMessage() != nil:
		return msg.GetVideoMessage().GetContextInfo()
	case msg.GetAudioMessage() != nil:
		return msg.GetAudioMessage().GetContextInfo()
	case msg.GetDocumentMessage() != nil:
		return msg.GetDocumentMessage().GetContextInfo()
	case msg.GetStickerMessage() != nil:
		return msg.GetStickerMessage().GetContextInfo()
	case msg.GetLocationMessage() != nil:
		return msg.GetLocationMessage().GetContextInfo()
	case msg.GetContactMessage() != nil:
		return msg.GetContactMessage().GetContextInfo()
	case msg.GetPollCreationMessage() != nil:
		return msg.GetPollCreationMessage().GetContextInfo()
	}
	return nil
}

func extractMessageSemantics(msg *waProto.Message) MessageSemantics {
	if msg == nil {
		return MessageSemantics{}
	}
	unwrapped, isEphemeral, isViewOnce := unwrapWhatsAppMessage(msg)
	msg = unwrapped
	if msg == nil {
		return MessageSemantics{}
	}
	if edited := msg.GetEditedMessage(); edited != nil && edited.GetMessage() != nil {
		inner := extractMessageSemantics(edited.GetMessage())
		return inner
	}
	if protocol := msg.GetProtocolMessage(); protocol != nil && protocol.GetEditedMessage() != nil {
		inner := extractMessageSemantics(protocol.GetEditedMessage())
		return inner
	}
	semantics := MessageSemantics{PayloadJSON: "{}"}
	payload := map[string]interface{}{}
	switch {
	case msg.GetPollCreationMessage() != nil:
		poll := msg.GetPollCreationMessage()
		options := make([]string, 0, len(poll.GetOptions()))
		for _, option := range poll.GetOptions() {
			if option != nil {
				options = append(options, option.GetOptionName())
			}
		}
		semantics.Kind, semantics.SearchText = "poll", poll.GetName()
		payload = map[string]interface{}{"question": poll.GetName(), "options": options, "selectable_count": poll.GetSelectableOptionsCount(), "end_time": poll.GetEndTime(), "allow_add_option": poll.GetAllowAddOption()}
	case msg.GetPollUpdateMessage() != nil:
		update := msg.GetPollUpdateMessage()
		key := update.GetPollCreationMessageKey()
		semantics.Kind = "poll_vote"
		payload = map[string]interface{}{"decrypted": false}
		if key != nil {
			payload["poll_message_id"] = key.GetID()
			payload["poll_chat_jid"] = key.GetRemoteJID()
			payload["poll_sender_jid"] = key.GetParticipant()
		}
	case msg.GetContactMessage() != nil:
		contact := msg.GetContactMessage()
		semantics.Kind, semantics.SearchText = "contact", contact.GetDisplayName()
		payload = map[string]interface{}{"display_name": contact.GetDisplayName(), "vcard": contact.GetVcard()}
	case msg.GetLocationMessage() != nil:
		location := msg.GetLocationMessage()
		semantics.Kind = "location"
		semantics.SearchText = strings.TrimSpace(location.GetName() + " " + location.GetAddress())
		payload = map[string]interface{}{"latitude": location.GetDegreesLatitude(), "longitude": location.GetDegreesLongitude(), "name": location.GetName(), "address": location.GetAddress()}
	case msg.GetEventMessage() != nil:
		semantics = extractEventMessageSemantics(msg.GetEventMessage())
		if isEphemeral || isViewOnce {
			_ = json.Unmarshal([]byte(semantics.PayloadJSON), &payload)
		} else {
			return semantics
		}
	case msg.GetStickerMessage() != nil:
		sticker := msg.GetStickerMessage()
		semantics.Kind = "sticker"
		payload = map[string]interface{}{"animated": sticker.GetIsAnimated(), "mimetype": sticker.GetMimetype(), "file_length": sticker.GetFileLength()}
	case msg.GetImageMessage() != nil:
		semantics.Kind = "image"
	case msg.GetVideoMessage() != nil:
		semantics.Kind = "video"
	case msg.GetAudioMessage() != nil:
		semantics.Kind = "audio"
		payload = map[string]interface{}{"voice_note": msg.GetAudioMessage().GetPTT(), "seconds": msg.GetAudioMessage().GetSeconds()}
	case msg.GetDocumentMessage() != nil:
		semantics.Kind = "document"
	case msg.GetExtendedTextMessage() != nil || msg.GetConversation() != "":
		semantics.Kind = "text"
	}
	if isEphemeral {
		payload["ephemeral"] = true
	}
	if isViewOnce {
		payload["view_once"] = true
	}
	if contextInfo := messageContextInfo(msg); contextInfo != nil {
		semantics.QuotedMessageID = contextInfo.GetStanzaID()
		semantics.QuotedSenderJID = contextInfo.GetParticipant()
		semantics.IsForwarded = contextInfo.GetIsForwarded()
		semantics.ForwardingScore = contextInfo.GetForwardingScore()
		if semantics.QuotedMessageID != "" && semantics.Kind == "text" {
			semantics.Kind = "reply"
		}
	}
	if encoded, err := json.Marshal(payload); err == nil {
		semantics.PayloadJSON = string(encoded)
	}
	return semantics
}

func enrichPollVoteSemantics(ctx context.Context, client *whatsmeow.Client, store *MessageStore, event *events.Message, semantics *MessageSemantics) {
	if semantics == nil || semantics.Kind != "poll_vote" || event == nil {
		return
	}
	payload := map[string]interface{}{}
	_ = json.Unmarshal([]byte(semantics.PayloadJSON), &payload)
	vote, err := client.DecryptPollVote(ctx, event)
	if err != nil || vote == nil {
		payload["decrypted"] = false
		semantics.PayloadJSON = mustJSON(payload)
		return
	}
	payload["decrypted"] = true
	selectedHashes := make([]string, 0, len(vote.GetSelectedOptions()))
	for _, value := range vote.GetSelectedOptions() {
		selectedHashes = append(selectedHashes, hex.EncodeToString(value))
	}
	payload["selected_option_hashes"] = selectedHashes
	pollID, _ := payload["poll_message_id"].(string)
	pollChat, _ := payload["poll_chat_jid"].(string)
	if pollChat == "" {
		pollChat = event.Info.Chat.String()
	}
	var pollJSON string
	if pollID != "" && store.db.QueryRow(
		`SELECT structured_data FROM messages WHERE id = ? AND chat_jid = ?`, pollID, pollChat,
	).Scan(&pollJSON) == nil {
		pollPayload := map[string]interface{}{}
		_ = json.Unmarshal([]byte(pollJSON), &pollPayload)
		selected := make([]string, 0, len(selectedHashes))
		if options, ok := pollPayload["options"].([]interface{}); ok {
			byHash := map[string]string{}
			for _, raw := range options {
				if option, ok := raw.(string); ok {
					hash := sha256.Sum256([]byte(option))
					byHash[hex.EncodeToString(hash[:])] = option
				}
			}
			for _, hash := range selectedHashes {
				if option, ok := byHash[hash]; ok {
					selected = append(selected, option)
				}
			}
		}
		payload["selected_options"] = selected
		semantics.SearchText = strings.Join(selected, " ")
	}
	semantics.PayloadJSON = mustJSON(payload)
}

func mustJSON(value interface{}) string {
	encoded, err := json.Marshal(value)
	if err != nil {
		return "{}"
	}
	return string(encoded)
}

// Database handler for storing message history
type MessageStore struct {
	db       *sql.DB
	storeDir string
	events   *eventBroker
}

// Initialize message store in the default local store directory
func NewMessageStore() (*MessageStore, error) {
	return NewMessageStoreAt("store")
}

// Initialize message store in a specified directory
func NewMessageStoreAt(storeDir string) (*MessageStore, error) {
	if strings.TrimSpace(storeDir) == "" {
		storeDir = "store"
	}
	if err := ensurePrivateDir(storeDir); err != nil {
		return nil, fmt.Errorf("failed to create store directory: %v", err)
	}

	dsn, err := sqliteFileDSN(filepath.Join(storeDir, "messages.db"), true, 10000)
	if err != nil {
		return nil, fmt.Errorf("failed to build message database DSN: %v", err)
	}

	// Open SQLite database for messages
	db, err := sql.Open(sqliteDriverName, dsn)
	if err != nil {
		return nil, fmt.Errorf("failed to open message database: %v", err)
	}
	db.SetMaxOpenConns(1)

	// Create tables if they don't exist
	_, err = db.Exec(`
		CREATE TABLE IF NOT EXISTS chats (
			jid TEXT PRIMARY KEY,
			name TEXT,
			last_message_time TIMESTAMP
		);
		
		CREATE TABLE IF NOT EXISTS messages (
			id TEXT,
			chat_jid TEXT,
			sender TEXT,
			content TEXT,
			timestamp TIMESTAMP,
			is_from_me BOOLEAN,
			media_type TEXT,
			filename TEXT,
			url TEXT,
			media_key BLOB,
			file_sha256 BLOB,
			file_enc_sha256 BLOB,
			file_length INTEGER,
			edited_at TIMESTAMP,
			deleted_at TIMESTAMP,
			message_kind TEXT NOT NULL DEFAULT '',
			structured_data TEXT NOT NULL DEFAULT '{}',
			quoted_message_id TEXT NOT NULL DEFAULT '',
			quoted_sender_jid TEXT NOT NULL DEFAULT '',
			is_forwarded BOOLEAN NOT NULL DEFAULT 0,
			forwarding_score INTEGER NOT NULL DEFAULT 0,
			PRIMARY KEY (id, chat_jid),
			FOREIGN KEY (chat_jid) REFERENCES chats(jid)
		);

		CREATE TABLE IF NOT EXISTS bridge_operations (
			idempotency_key TEXT PRIMARY KEY,
			operation TEXT NOT NULL,
			status TEXT NOT NULL CHECK(status IN ('pending','sent','failed')),
			result_message TEXT,
			whatsapp_message_id TEXT,
			created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
			updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
		);

		CREATE INDEX IF NOT EXISTS idx_bridge_operations_status_updated
			ON bridge_operations(status, updated_at);

		CREATE TABLE IF NOT EXISTS bridge_events (
			id INTEGER PRIMARY KEY AUTOINCREMENT,
			event_type TEXT NOT NULL,
			detail TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
		);

		CREATE INDEX IF NOT EXISTS idx_bridge_events_occurred_at
			ON bridge_events(occurred_at DESC);

		CREATE TABLE IF NOT EXISTS call_events (
			sequence INTEGER PRIMARY KEY AUTOINCREMENT,
			call_id TEXT NOT NULL,
			event_type TEXT NOT NULL,
			from_jid TEXT NOT NULL DEFAULT '',
			creator_jid TEXT NOT NULL DEFAULT '',
			creator_alt_jid TEXT NOT NULL DEFAULT '',
			group_jid TEXT NOT NULL DEFAULT '',
			media TEXT NOT NULL DEFAULT '',
			reason TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL,
			UNIQUE(call_id, event_type)
		);

		CREATE INDEX IF NOT EXISTS idx_call_events_occurred_at
			ON call_events(occurred_at DESC);

		CREATE TABLE IF NOT EXISTS message_receipts (
			message_id TEXT NOT NULL,
			chat_jid TEXT NOT NULL,
			receipt_type TEXT NOT NULL,
			receipt_timestamp TIMESTAMP NOT NULL,
			message_sender TEXT NOT NULL DEFAULT '',
			PRIMARY KEY(message_id, chat_jid, receipt_type, message_sender)
		);

		CREATE INDEX IF NOT EXISTS idx_message_receipts_timestamp
			ON message_receipts(receipt_timestamp DESC);

		CREATE TABLE IF NOT EXISTS message_events (
			id INTEGER PRIMARY KEY AUTOINCREMENT,
			event_kind TEXT NOT NULL CHECK(event_kind IN ('edit','revoke','reaction')),
			target_message_id TEXT NOT NULL,
			chat_jid TEXT NOT NULL,
			actor_jid TEXT NOT NULL DEFAULT '',
			value TEXT NOT NULL DEFAULT '',
			source_message_id TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL,
			UNIQUE(event_kind, target_message_id, chat_jid, actor_jid, source_message_id)
		);

		CREATE INDEX IF NOT EXISTS idx_message_events_target
			ON message_events(chat_jid, target_message_id, occurred_at DESC);

		CREATE TABLE IF NOT EXISTS message_reactions (
			target_message_id TEXT NOT NULL,
			chat_jid TEXT NOT NULL,
			actor_jid TEXT NOT NULL,
			emoji TEXT NOT NULL,
			updated_at TIMESTAMP NOT NULL,
			PRIMARY KEY(target_message_id, chat_jid, actor_jid)
		);

		CREATE TABLE IF NOT EXISTS agent_events (
			sequence INTEGER PRIMARY KEY AUTOINCREMENT,
			event_kind TEXT NOT NULL CHECK(event_kind IN ('message','edit','revoke','reaction','receipt')),
			message_id TEXT NOT NULL,
			chat_jid TEXT NOT NULL,
			actor_jid TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL,
			dedupe_key TEXT NOT NULL UNIQUE
		);

		CREATE INDEX IF NOT EXISTS idx_agent_events_chat_sequence ON agent_events(chat_jid, sequence);
		CREATE INDEX IF NOT EXISTS idx_agent_events_kind_sequence ON agent_events(event_kind, sequence);

		CREATE TABLE IF NOT EXISTS schema_metadata (
			key TEXT PRIMARY KEY,
			value TEXT NOT NULL,
			updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
		);
	`)
	if err != nil {
		db.Close()
		return nil, fmt.Errorf("failed to create tables: %v", err)
	}
	if err := migrateMessageClassificationForeignKey(db); err != nil {
		db.Close()
		return nil, fmt.Errorf("failed to migrate message classification schema: %v", err)
	}
	for _, migration := range []struct{ table, column, definition string }{
		{"messages", "edited_at", "TIMESTAMP"},
		{"messages", "deleted_at", "TIMESTAMP"},
		{"messages", "message_kind", "TEXT NOT NULL DEFAULT ''"},
		{"messages", "structured_data", "TEXT NOT NULL DEFAULT '{}'"},
		{"messages", "quoted_message_id", "TEXT NOT NULL DEFAULT ''"},
		{"messages", "quoted_sender_jid", "TEXT NOT NULL DEFAULT ''"},
		{"messages", "is_forwarded", "BOOLEAN NOT NULL DEFAULT 0"},
		{"messages", "forwarding_score", "INTEGER NOT NULL DEFAULT 0"},
		{"bridge_operations", "whatsapp_message_id", "TEXT"},
	} {
		if err := ensureSQLiteColumn(db, migration.table, migration.column, migration.definition); err != nil {
			db.Close()
			return nil, fmt.Errorf("failed to add %s.%s: %v", migration.table, migration.column, err)
		}
	}
	if _, err := db.Exec(
		`INSERT INTO schema_metadata(key, value, updated_at) VALUES ('message_schema_version', ?, CURRENT_TIMESTAMP)
		 ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP`,
		strconv.Itoa(messageSchemaVersion),
	); err != nil {
		db.Close()
		return nil, fmt.Errorf("failed to record message schema version: %v", err)
	}
	if err := ensureSearchIndex(db); err != nil {
		db.Close()
		return nil, fmt.Errorf("failed to prepare search index: %v", err)
	}
	if err := ensureExtensionSchema(db); err != nil {
		db.Close()
		return nil, fmt.Errorf("failed to initialize bridge extensions: %v", err)
	}
	for _, indexSQL := range []string{
		`CREATE INDEX IF NOT EXISTS idx_chats_last_message_time ON chats(last_message_time DESC)`,
		`CREATE INDEX IF NOT EXISTS idx_messages_chat_timestamp ON messages(chat_jid, timestamp DESC)`,
		`CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(timestamp DESC)`,
		`CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender)`,
		`CREATE INDEX IF NOT EXISTS idx_messages_chat_from_me_ts ON messages(chat_jid, is_from_me, timestamp DESC)`,
		`CREATE INDEX IF NOT EXISTS idx_messages_media_type_ts ON messages(media_type, timestamp DESC) WHERE media_type <> ''`,
	} {
		if _, err := db.Exec(indexSQL); err != nil {
			db.Close()
			return nil, fmt.Errorf("failed to create message index: %v", err)
		}
	}

	return &MessageStore{db: db, storeDir: storeDir, events: newEventBroker()}, nil
}

func recordAgentEvent(tx *sql.Tx, kind, messageID, chatJID, actorJID string, occurredAt time.Time, dedupeKey string) error {
	_, err := recordAgentEventSeq(tx, kind, messageID, chatJID, actorJID, occurredAt, dedupeKey)
	return err
}

func recordAgentEventSeq(tx *sql.Tx, kind, messageID, chatJID, actorJID string, occurredAt time.Time, dedupeKey string) (int64, error) {
	if strings.TrimSpace(dedupeKey) == "" {
		return 0, fmt.Errorf("agent event dedupe key is required")
	}
	if occurredAt.IsZero() {
		occurredAt = time.Now().UTC()
	} else {
		occurredAt = occurredAt.UTC()
	}
	res, err := tx.Exec(
		`INSERT OR IGNORE INTO agent_events(event_kind, message_id, chat_jid, actor_jid, occurred_at, dedupe_key)
		 VALUES (?, ?, ?, ?, ?, ?)`,
		kind, messageID, chatJID, actorJID, occurredAt, dedupeKey,
	)
	if err != nil {
		return 0, err
	}
	var seq int64
	if affected, affErr := res.RowsAffected(); affErr == nil && affected > 0 {
		if insertedID, idErr := res.LastInsertId(); idErr == nil && insertedID > 0 {
			seq = insertedID
		}
	}
	_, err = tx.Exec(
		`DELETE FROM agent_events WHERE sequence <= (SELECT COALESCE(MAX(sequence), 0) - 50000 FROM agent_events)`,
	)
	return seq, err
}

func ensureSQLiteColumn(db *sql.DB, table, column, definition string) error {
	rows, err := db.Query(fmt.Sprintf("PRAGMA table_info(%s)", table))
	if err != nil {
		return err
	}
	found := false
	for rows.Next() {
		var cid int
		var name, dataType string
		var notNull, primaryKey int
		var defaultValue interface{}
		if err := rows.Scan(&cid, &name, &dataType, &notNull, &defaultValue, &primaryKey); err != nil {
			rows.Close()
			return err
		}
		if name == column {
			found = true
		}
	}
	if err := rows.Close(); err != nil {
		return err
	}
	if found {
		return nil
	}
	_, err = db.Exec(fmt.Sprintf("ALTER TABLE %s ADD COLUMN %s %s", table, column, definition))
	return err
}

func (store *MessageStore) recordBridgeEvent(eventType, detail string) error {
	if strings.TrimSpace(eventType) == "" {
		return fmt.Errorf("bridge event type is required")
	}
	_, err := store.db.Exec(
		`INSERT INTO bridge_events(event_type, detail) VALUES (?, ?)`,
		eventType, detail,
	)
	if err == nil {
		_, err = store.db.Exec(
			`DELETE FROM bridge_events WHERE id <= (SELECT COALESCE(MAX(id), 0) - 10000 FROM bridge_events)`,
		)
	}
	return err
}

func (store *MessageStore) recordCallEvent(eventType string, meta types.BasicCallMeta, media, reason string) error {
	if strings.TrimSpace(meta.CallID) == "" {
		return errors.New("call event is missing call ID")
	}
	timestamp := meta.Timestamp
	if timestamp.IsZero() {
		timestamp = time.Now().UTC()
	} else {
		timestamp = timestamp.UTC()
	}
	_, err := store.db.Exec(
		`INSERT INTO call_events
		 (call_id, event_type, from_jid, creator_jid, creator_alt_jid, group_jid, media, reason, occurred_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(call_id, event_type) DO UPDATE SET
		 from_jid = excluded.from_jid,
		 creator_jid = excluded.creator_jid,
		 creator_alt_jid = excluded.creator_alt_jid,
		 group_jid = excluded.group_jid,
		 media = excluded.media,
		 reason = excluded.reason,
		 occurred_at = excluded.occurred_at`,
		meta.CallID, eventType, meta.From.String(), meta.CallCreator.String(),
		meta.CallCreatorAlt.String(), meta.GroupJID.String(), media, reason, timestamp,
	)
	return err
}

func (store *MessageStore) callOfferIdentity(callID string) (types.JID, error) {
	var creator string
	var offeredAt time.Time
	err := store.db.QueryRow(
		`SELECT creator_jid, occurred_at FROM call_events WHERE call_id = ? AND event_type = 'offer'`, callID,
	).Scan(&creator, &offeredAt)
	if err != nil {
		return types.EmptyJID, err
	}
	if offeredAt.Before(time.Now().Add(-10*time.Minute)) || offeredAt.After(time.Now().Add(5*time.Minute)) {
		return types.EmptyJID, errors.New("recorded call offer is stale")
	}
	var terminalCount int
	err = store.db.QueryRow(
		`SELECT COUNT(*) FROM call_events
		 WHERE call_id = ? AND event_type IN ('accept', 'terminate', 'remote_reject', 'local_reject')`, callID,
	).Scan(&terminalCount)
	if err != nil {
		return types.EmptyJID, err
	}
	if terminalCount > 0 {
		return types.EmptyJID, errors.New("recorded call offer is no longer active")
	}
	return parseUserJID(creator, "recorded call creator")
}

func (store *MessageStore) recordReceipt(receipt *events.Receipt) error {
	if receipt == nil || len(receipt.MessageIDs) == 0 {
		return nil
	}
	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	receiptTime := receipt.Timestamp.UTC()
	receiptSeqs := make(map[string]int64, len(receipt.MessageIDs))
	for _, messageID := range receipt.MessageIDs {
		_, err = tx.Exec(
			`INSERT INTO message_receipts
			 (message_id, chat_jid, receipt_type, receipt_timestamp, message_sender)
			 VALUES (?, ?, ?, ?, ?)
			 ON CONFLICT(message_id, chat_jid, receipt_type, message_sender)
			 DO UPDATE SET receipt_timestamp = excluded.receipt_timestamp`,
			string(messageID), receipt.Chat.String(), string(receipt.Type), receiptTime, receipt.MessageSender.String(),
		)
		if err != nil {
			return err
		}
		key := fmt.Sprintf("receipt:%s:%s:%s:%s", receipt.Chat.String(), messageID, receipt.Type, receipt.MessageSender.String())
		var seq int64
		seq, err = recordAgentEventSeq(tx, "receipt", string(messageID), receipt.Chat.String(), receipt.MessageSender.String(), receiptTime, key)
		if err != nil {
			return err
		}
		receiptSeqs[string(messageID)] = seq
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	for _, messageID := range receipt.MessageIDs {
		if strings.TrimSpace(string(messageID)) != "" {
			store.publishAgentEventWithSeq("receipt", string(messageID), receipt.Chat.String(), receipt.MessageSender.String(), receipt.Timestamp, receiptSeqs[string(messageID)])
		}
	}
	return nil
}

func isLatestBridgeEventLoggedOut(db *sql.DB) bool {
	if db == nil {
		return false
	}
	var eventType string
	err := db.QueryRow(
		`SELECT event_type FROM bridge_events WHERE event_type IN ('logged_out', 'connected') ORDER BY id DESC LIMIT 1`,
	).Scan(&eventType)
	return err == nil && eventType == "logged_out"
}

func (store *MessageStore) operationalSummary() map[string]interface{} {
	if store == nil || store.db == nil {
		return map[string]interface{}{
			"event_count":   0,
			"receipt_count": 0,
			"storage":       storeHealth.snapshot(),
		}
	}
	var eventCount, receiptCount, chatCount, messageCount, identityCount int
	var historyBatches, offlineSyncCompletedCount, addressBookSyncedCount int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM bridge_events`).Scan(&eventCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM message_receipts`).Scan(&receiptCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM chats`).Scan(&chatCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM messages`).Scan(&messageCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM contact_identities`).Scan(&identityCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM bridge_events WHERE event_type = 'history_sync_received'`).Scan(&historyBatches)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM bridge_events WHERE event_type = 'offline_sync_completed'`).Scan(&offlineSyncCompletedCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM bridge_events WHERE event_type = 'address_book_synced'`).Scan(&addressBookSyncedCount)
	offlineCompleted := offlineSyncCompletedCount > 0
	addressBookSynced := addressBookSyncedCount > 0
	syncStage := "synced"
	if !offlineCompleted && chatCount == 0 && historyBatches == 0 {
		syncStage = "syncing_history"
	} else if !offlineCompleted {
		syncStage = "streaming_history"
	}
	summary := map[string]interface{}{
		"event_count":   eventCount,
		"receipt_count": receiptCount,
		"storage":       storeHealth.snapshot(),
		"sync": map[string]interface{}{
			"chats":                  chatCount,
			"messages":               messageCount,
			"identities":             identityCount,
			"history_sync_batches":   historyBatches,
			"offline_sync_completed": offlineCompleted,
			"address_book_synced":    addressBookSynced,
			"stage":                  syncStage,
		},
	}
	var eventType, detail, occurredAt string
	if err := store.db.QueryRow(
		`SELECT event_type, detail, occurred_at FROM bridge_events ORDER BY id DESC LIMIT 1`,
	).Scan(&eventType, &detail, &occurredAt); err == nil {
		summary["latest_event"] = map[string]string{
			"type": eventType, "detail": detail, "occurred_at": occurredAt,
		}
	}
	return summary
}

func (store *MessageStore) reserveBridgeOperation(key, operation string) (string, string, bool, error) {
	return store.reserveBridgeOperationWithMessageID(key, operation, "")
}

func (store *MessageStore) reserveBridgeOperationWithMessageID(key, operation, messageID string) (string, string, bool, error) {
	if key == "" {
		return "", "", false, fmt.Errorf("idempotency key is required")
	}
	tx, err := store.db.Begin()
	if err != nil {
		return "", "", false, err
	}
	defer tx.Rollback()
	result, err := tx.Exec(
		`INSERT OR IGNORE INTO bridge_operations(idempotency_key, operation, status, whatsapp_message_id) VALUES (?, ?, 'pending', ?)`,
		key, operation, messageID,
	)
	if err != nil {
		return "", "", false, err
	}
	rows, err := result.RowsAffected()
	if err != nil {
		return "", "", false, err
	}
	var status, message, existingOperation string
	if err := tx.QueryRow(
		`SELECT operation, status, COALESCE(result_message, '') FROM bridge_operations WHERE idempotency_key = ?`, key,
	).Scan(&existingOperation, &status, &message); err != nil {
		return "", "", false, err
	}
	if existingOperation != operation {
		return "", "", false, fmt.Errorf("idempotency key belongs to another operation")
	}
	if err := tx.Commit(); err != nil {
		return "", "", false, err
	}
	return status, message, rows == 1, nil
}

func (store *MessageStore) finishBridgeOperation(key, status, message, whatsappMessageID string) error {
	if status != "sent" && status != "failed" {
		return fmt.Errorf("invalid bridge operation status")
	}
	result, err := store.db.Exec(
		`UPDATE bridge_operations SET status = ?, result_message = ?, whatsapp_message_id = ?, updated_at = CURRENT_TIMESTAMP
		 WHERE idempotency_key = ? AND status = 'pending'`,
		status, message, whatsappMessageID, key,
	)
	if err != nil {
		return err
	}
	rows, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return fmt.Errorf("bridge operation is not pending")
	}
	return nil
}

func (store *MessageStore) bridgeOperationMessageID(key string) string {
	var messageID string
	_ = store.db.QueryRow(
		`SELECT COALESCE(whatsapp_message_id, '') FROM bridge_operations WHERE idempotency_key = ?`, key,
	).Scan(&messageID)
	return messageID
}

func bridgeOperationFingerprint(operation string, values ...string) string {
	hash := sha256.New()
	hash.Write([]byte(operation))
	for _, value := range values {
		hash.Write([]byte{0})
		hash.Write([]byte(value))
	}
	return fmt.Sprintf("%s:%x", operation, hash.Sum(nil)[:16])
}

func (store *MessageStore) messageIdentity(messageID, chatJID string) (sender, content string, fromMe, deleted bool, err error) {
	var deletedAt sql.NullTime
	err = store.db.QueryRow(
		`SELECT COALESCE(sender, ''), COALESCE(content, ''), is_from_me, deleted_at FROM messages WHERE id = ? AND chat_jid = ?`,
		messageID, chatJID,
	).Scan(&sender, &content, &fromMe, &deletedAt)
	return sender, content, fromMe, deletedAt.Valid, err
}

func (store *MessageStore) statusMessageIdentity(messageID string) (sender string, timestamp time.Time, deleted bool, err error) {
	var deletedAt sql.NullTime
	err = store.db.QueryRow(
		`SELECT COALESCE(sender, ''), timestamp, deleted_at FROM messages WHERE id = ? AND chat_jid = ?`,
		messageID, types.StatusBroadcastJID.String(),
	).Scan(&sender, &timestamp, &deletedAt)
	return sender, timestamp, deletedAt.Valid, err
}

// Older repository databases referenced messages(id), but messages uses the
// composite key (id, chat_jid). SQLite rejects all message writes when any
// table contains that mismatched foreign key, so repair it without discarding
// existing classifications.
func migrateMessageClassificationForeignKey(db *sql.DB) error {
	var schema string
	err := db.QueryRow(`SELECT sql FROM sqlite_master WHERE type='table' AND name='message_classification'`).Scan(&schema)
	if err == sql.ErrNoRows {
		return nil
	}
	if err != nil {
		return err
	}
	normalized := strings.ToLower(strings.Join(strings.Fields(schema), " "))
	compact := strings.ReplaceAll(normalized, " ", "")
	if !strings.Contains(compact, "foreignkey(message_id)referencesmessages(id)") {
		return nil
	}

	db.SetMaxOpenConns(1)
	statements := []string{
		`PRAGMA foreign_keys = OFF`,
		`BEGIN IMMEDIATE`,
		`ALTER TABLE message_classification RENAME TO message_classification_legacy`,
		`CREATE TABLE message_classification (
			message_id TEXT NOT NULL,
			chat_jid TEXT NOT NULL,
			sender TEXT NOT NULL,
			category TEXT,
			risk_level TEXT,
			priority TEXT,
			confidence REAL,
			classified_at TIMESTAMP,
			PRIMARY KEY (message_id, chat_jid),
			FOREIGN KEY (message_id, chat_jid) REFERENCES messages(id, chat_jid),
			FOREIGN KEY (chat_jid) REFERENCES chats(jid)
		)`,
		`INSERT OR IGNORE INTO message_classification
			(message_id, chat_jid, sender, category, risk_level, priority, confidence, classified_at)
			SELECT message_id, chat_jid, sender, category, risk_level, priority, confidence, classified_at
			FROM message_classification_legacy`,
		`DROP TABLE message_classification_legacy`,
		`CREATE INDEX IF NOT EXISTS idx_classification_status ON message_classification(category, risk_level)`,
		`COMMIT`,
		`PRAGMA foreign_keys = ON`,
	}
	for _, statement := range statements {
		if _, err := db.Exec(statement); err != nil {
			_, _ = db.Exec(`ROLLBACK`)
			_, _ = db.Exec(`PRAGMA foreign_keys = ON`)
			return err
		}
	}
	return nil
}

// Close the database connection
func (store *MessageStore) Close() error {
	if store != nil && store.db != nil {
		_, _ = store.db.Exec(`PRAGMA optimize`)
		_, _ = store.db.Exec(`PRAGMA wal_checkpoint(TRUNCATE)`)
		return store.db.Close()
	}
	return nil
}

func pruneTerminalBridgeOperations(db *sql.DB, retention time.Duration) {
	if db == nil || retention <= 0 {
		return
	}
	cutoff := time.Now().UTC().Add(-retention)
	// Never prune 'pending' blockers; only retire aged terminal 'sent'/'failed' entries.
	_, _ = db.Exec(
		`DELETE FROM bridge_operations
		 WHERE status IN ('sent', 'failed')
		   AND `+sqlTimestampJulianExpr("updated_at")+` < julianday(?)`,
		cutoff,
	)
}

func checkpointAndOptimizeStore(db *sql.DB) {
	if db == nil {
		return
	}
	pruneTerminalBridgeOperations(db, 180*24*time.Hour)
	_, _ = db.Exec(`PRAGMA wal_checkpoint(PASSIVE)`)
	_, _ = db.Exec(`PRAGMA optimize`)
}

func startPeriodicStoreMaintenance(stop <-chan struct{}, interval time.Duration, dbs ...*sql.DB) {
	if interval <= 0 {
		return
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-stop:
			return
		case <-ticker.C:
			for _, db := range dbs {
				checkpointAndOptimizeStore(db)
			}
		}
	}
}

func storeChatTx(exec sqlExecutor, jid, name string, lastMessageTime time.Time) error {
	lastUTC := lastMessageTime.UTC()
	_, err := exec.Exec(
		`INSERT INTO chats (jid, name, last_message_time) VALUES (?, ?, ?)
		 ON CONFLICT(jid) DO UPDATE SET
		 name = CASE WHEN excluded.name <> '' THEN excluded.name ELSE chats.name END,
		 last_message_time = CASE
			WHEN COALESCE(julianday(excluded.last_message_time), julianday(substr(excluded.last_message_time, 1, 19)), 0)
			  >= COALESCE(julianday(chats.last_message_time), julianday(substr(chats.last_message_time, 1, 19)), 0)
			THEN excluded.last_message_time
			ELSE chats.last_message_time
		 END`,
		jid, name, lastUTC,
	)
	if err == nil && jid != "" && !strings.HasSuffix(jid, "@g.us") && !strings.HasSuffix(jid, "@broadcast") && !strings.HasSuffix(jid, "@newsletter") {
		_ = upsertContactIdentity(exec, jid, jid, classifyIdentityKind(jid), name)
	}
	return err
}

// Store a chat in the database
func (store *MessageStore) StoreChat(jid, name string, lastMessageTime time.Time) error {
	return storeChatTx(store.db, jid, name, lastMessageTime)
}

// Store a message in the database
func (store *MessageStore) StoreMessage(id, chatJID, sender, content string, timestamp time.Time, isFromMe bool,
	mediaType, filename, url string, mediaKey, fileSHA256, fileEncSHA256 []byte, fileLength uint64,
	semantics MessageSemantics, emitAgentEvent bool) error {
	// Only store if there's actual content or media
	if content == "" && mediaType == "" && semantics.Kind == "" {
		return nil
	}
	if strings.TrimSpace(semantics.PayloadJSON) == "" {
		semantics.PayloadJSON = "{}"
	}

	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	seq, err := storeMessageTxSeq(tx, id, chatJID, sender, content, timestamp, isFromMe,
		mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength,
		semantics, emitAgentEvent)
	if err != nil {
		return err
	}
	if isFromMe && strings.TrimSpace(id) != "" {
		if _, err := tx.Exec(
			`UPDATE bridge_operations
			 SET status = 'sent', result_message = 'Reconciled from observed WhatsApp message', updated_at = CURRENT_TIMESTAMP
			 WHERE status = 'pending' AND whatsapp_message_id = ?`,
			id,
		); err != nil {
			return err
		}
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	if emitAgentEvent {
		store.publishAgentEventWithSeq("message", id, chatJID, sender, timestamp, seq)
	}
	return nil
}

func storeMessageTx(tx *sql.Tx, id, chatJID, sender, content string, timestamp time.Time, isFromMe bool,
	mediaType, filename, url string, mediaKey, fileSHA256, fileEncSHA256 []byte, fileLength uint64,
	semantics MessageSemantics, emitAgentEvent bool) error {
	_, err := storeMessageTxSeq(tx, id, chatJID, sender, content, timestamp, isFromMe,
		mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength,
		semantics, emitAgentEvent)
	return err
}

func storeMessageTxSeq(tx *sql.Tx, id, chatJID, sender, content string, timestamp time.Time, isFromMe bool,
	mediaType, filename, url string, mediaKey, fileSHA256, fileEncSHA256 []byte, fileLength uint64,
	semantics MessageSemantics, emitAgentEvent bool) (int64, error) {
	if timestamp.IsZero() {
		timestamp = time.Now().UTC()
	} else {
		timestamp = timestamp.UTC()
	}
	_, err := tx.Exec(
		`INSERT INTO messages
		(id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, url, media_key, file_sha256, file_enc_sha256, file_length,
		 message_kind, structured_data, quoted_message_id, quoted_sender_jid, is_forwarded, forwarding_score)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(id, chat_jid) DO UPDATE SET
			sender = excluded.sender,
			content = CASE WHEN messages.edited_at IS NULL THEN excluded.content ELSE messages.content END,
			timestamp = excluded.timestamp,
			is_from_me = excluded.is_from_me,
			media_type = excluded.media_type,
			filename = CASE WHEN messages.filename <> '' THEN messages.filename ELSE excluded.filename END,
			url = excluded.url,
			media_key = excluded.media_key,
			file_sha256 = excluded.file_sha256,
			file_enc_sha256 = excluded.file_enc_sha256,
			file_length = excluded.file_length,
			message_kind = CASE WHEN excluded.message_kind <> '' THEN excluded.message_kind ELSE messages.message_kind END,
			structured_data = CASE WHEN excluded.structured_data <> '{}' THEN excluded.structured_data ELSE messages.structured_data END,
			quoted_message_id = CASE WHEN excluded.quoted_message_id <> '' THEN excluded.quoted_message_id ELSE messages.quoted_message_id END,
			quoted_sender_jid = CASE WHEN excluded.quoted_sender_jid <> '' THEN excluded.quoted_sender_jid ELSE messages.quoted_sender_jid END,
			is_forwarded = CASE WHEN excluded.is_forwarded THEN 1 ELSE messages.is_forwarded END,
			forwarding_score = MAX(messages.forwarding_score, excluded.forwarding_score)`,
		id, chatJID, sender, content, timestamp, isFromMe, mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength,
		semantics.Kind, semantics.PayloadJSON, semantics.QuotedMessageID, semantics.QuotedSenderJID, semantics.IsForwarded, semantics.ForwardingScore,
	)
	if err != nil {
		return 0, err
	}
	if emitAgentEvent {
		key := fmt.Sprintf("message:%s:%s", chatJID, id)
		return recordAgentEventSeq(tx, "message", id, chatJID, sender, timestamp, key)
	}
	return 0, nil
}

func storeMessageDirectPath(exec sqlExecutor, id, chatJID, directPath string) {
	dp := strings.TrimSpace(directPath)
	if exec == nil || dp == "" || strings.TrimSpace(id) == "" || strings.TrimSpace(chatJID) == "" {
		return
	}
	_, _ = exec.Exec(
		`UPDATE messages SET direct_path = ? WHERE id = ? AND chat_jid = ? AND direct_path = ''`,
		dp, id, chatJID,
	)
}

func (store *MessageStore) finishSentBridgeMessage(
	key, resultMessage, messageID, chatJID, sender string,
	message *waProto.Message, sentAt time.Time,
) error {
	if strings.TrimSpace(messageID) == "" || strings.TrimSpace(chatJID) == "" || message == nil {
		return errors.New("sent message persistence requires message ID, chat JID, and payload")
	}
	if sentAt.IsZero() {
		sentAt = time.Now()
	}
	content := extractTextContent(message)
	semantics := extractMessageSemantics(message)
	if content == "" {
		content = semantics.SearchText
	}
	mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength := extractMediaInfo(message)
	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if err = storeChatTx(tx, chatJID, "", sentAt); err != nil {
		return err
	}
	sentSeq, err := storeMessageTxSeq(tx, messageID, chatJID, sender, content, sentAt, true,
		mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength,
		semantics, true)
	if err != nil {
		return err
	}
	storeMessageDirectPath(tx, messageID, chatJID, extractMediaDirectPath(message))
	result, err := tx.Exec(
		`UPDATE bridge_operations SET status = 'sent', result_message = ?, whatsapp_message_id = ?, updated_at = CURRENT_TIMESTAMP
		 WHERE idempotency_key = ? AND status = 'pending'`,
		resultMessage, messageID, key,
	)
	if err != nil {
		return err
	}
	rows, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return errors.New("bridge operation is not pending")
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	store.publishAgentEventWithSeq("message", messageID, chatJID, sender, sentAt, sentSeq)
	return nil
}

func (store *MessageStore) finishEditedBridgeMessage(
	key, messageID, chatJID, actorJID, content, sourceMessageID string, editedAt time.Time,
) error {
	if strings.TrimSpace(messageID) == "" || strings.TrimSpace(chatJID) == "" || strings.TrimSpace(content) == "" {
		return errors.New("edited message persistence requires message ID, chat JID, and content")
	}
	if editedAt.IsZero() {
		editedAt = time.Now().UTC()
	} else {
		editedAt = editedAt.UTC()
	}
	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	result, err := tx.Exec(
		`UPDATE messages SET content = ?, edited_at = ?
		 WHERE id = ? AND chat_jid = ? AND is_from_me = 1 AND deleted_at IS NULL`,
		content, editedAt, messageID, chatJID,
	)
	if err != nil {
		return err
	}
	rows, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return errors.New("editable sent message is unavailable")
	}
	if strings.TrimSpace(sourceMessageID) == "" {
		sourceMessageID = "bridge:" + key
	}
	if _, err = tx.Exec(
		`INSERT OR IGNORE INTO message_events
		 (event_kind, target_message_id, chat_jid, actor_jid, value, source_message_id, occurred_at)
		 VALUES ('edit', ?, ?, ?, ?, ?, ?)`,
		messageID, chatJID, actorJID, content, sourceMessageID, editedAt,
	); err != nil {
		return err
	}
	dedupeKey := fmt.Sprintf("mutation:edit:%s:%s:%s:%s", chatJID, messageID, actorJID, sourceMessageID)
	editSeq, err := recordAgentEventSeq(tx, "edit", messageID, chatJID, actorJID, editedAt, dedupeKey)
	if err != nil {
		return err
	}
	result, err = tx.Exec(
		`UPDATE bridge_operations SET status = 'sent', result_message = 'Message edited', whatsapp_message_id = ?, updated_at = CURRENT_TIMESTAMP
		 WHERE idempotency_key = ? AND status = 'pending'`,
		messageID, key,
	)
	if err != nil {
		return err
	}
	rows, err = result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return errors.New("bridge operation is not pending")
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	store.publishAgentEventWithSeq("edit", messageID, chatJID, actorJID, editedAt, editSeq)
	return nil
}

func (store *MessageStore) finishReactionBridgeMessage(
	key, targetMessageID, chatJID, actorJID, emoji, sourceMessageID string, occurredAt time.Time,
) error {
	if strings.TrimSpace(targetMessageID) == "" || strings.TrimSpace(chatJID) == "" || strings.TrimSpace(sourceMessageID) == "" {
		return errors.New("reaction persistence requires target, chat, and source message IDs")
	}
	if occurredAt.IsZero() {
		occurredAt = time.Now().UTC()
	} else {
		occurredAt = occurredAt.UTC()
	}
	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var targetExists int
	if err = tx.QueryRow(
		`SELECT COUNT(*) FROM messages WHERE id = ? AND chat_jid = ? AND deleted_at IS NULL`,
		targetMessageID, chatJID,
	).Scan(&targetExists); err != nil {
		return err
	}
	if targetExists != 1 {
		return errors.New("reaction target is unavailable")
	}
	if emoji == "" {
		_, err = tx.Exec(
			`DELETE FROM message_reactions WHERE target_message_id = ? AND chat_jid = ? AND actor_jid = ?`,
			targetMessageID, chatJID, actorJID,
		)
	} else {
		_, err = tx.Exec(
			`INSERT INTO message_reactions(target_message_id, chat_jid, actor_jid, emoji, updated_at)
			 VALUES (?, ?, ?, ?, ?)
			 ON CONFLICT(target_message_id, chat_jid, actor_jid)
			 DO UPDATE SET emoji = excluded.emoji, updated_at = excluded.updated_at`,
			targetMessageID, chatJID, actorJID, emoji, occurredAt,
		)
	}
	if err != nil {
		return err
	}
	if _, err = tx.Exec(
		`INSERT OR IGNORE INTO message_events
		 (event_kind, target_message_id, chat_jid, actor_jid, value, source_message_id, occurred_at)
		 VALUES ('reaction', ?, ?, ?, ?, ?, ?)`,
		targetMessageID, chatJID, actorJID, emoji, sourceMessageID, occurredAt,
	); err != nil {
		return err
	}
	dedupeKey := fmt.Sprintf("mutation:reaction:%s:%s:%s:%s", chatJID, targetMessageID, actorJID, sourceMessageID)
	reactSeq, err := recordAgentEventSeq(tx, "reaction", targetMessageID, chatJID, actorJID, occurredAt, dedupeKey)
	if err != nil {
		return err
	}
	resultMessage := "Reaction removed"
	if emoji != "" {
		resultMessage = fmt.Sprintf("Reacted with %s", emoji)
	}
	result, err := tx.Exec(
		`UPDATE bridge_operations SET status = 'sent', result_message = ?, whatsapp_message_id = ?, updated_at = CURRENT_TIMESTAMP
		 WHERE idempotency_key = ? AND status = 'pending'`,
		resultMessage, sourceMessageID, key,
	)
	if err != nil {
		return err
	}
	rows, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return errors.New("bridge operation is not pending")
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	store.publishAgentEventWithSeq("reaction", targetMessageID, chatJID, actorJID, occurredAt, reactSeq)
	return nil
}

func (store *MessageStore) finishRevokedBridgeMessage(
	key, targetMessageID, chatJID, actorJID, sourceMessageID string, occurredAt time.Time,
) error {
	if strings.TrimSpace(targetMessageID) == "" || strings.TrimSpace(chatJID) == "" || strings.TrimSpace(sourceMessageID) == "" {
		return errors.New("revocation persistence requires target, chat, and source message IDs")
	}
	if occurredAt.IsZero() {
		occurredAt = time.Now().UTC()
	} else {
		occurredAt = occurredAt.UTC()
	}
	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	result, err := tx.Exec(
		`UPDATE messages SET deleted_at = ?
		 WHERE id = ? AND chat_jid = ? AND is_from_me = 1 AND deleted_at IS NULL`,
		occurredAt, targetMessageID, chatJID,
	)
	if err != nil {
		return err
	}
	rows, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return errors.New("revocable sent message is unavailable")
	}
	if _, err = tx.Exec(
		`INSERT OR IGNORE INTO message_events
		 (event_kind, target_message_id, chat_jid, actor_jid, value, source_message_id, occurred_at)
		 VALUES ('revoke', ?, ?, ?, '', ?, ?)`,
		targetMessageID, chatJID, actorJID, sourceMessageID, occurredAt,
	); err != nil {
		return err
	}
	dedupeKey := fmt.Sprintf("mutation:revoke:%s:%s:%s:%s", chatJID, targetMessageID, actorJID, sourceMessageID)
	revokeSeq, err := recordAgentEventSeq(tx, "revoke", targetMessageID, chatJID, actorJID, occurredAt, dedupeKey)
	if err != nil {
		return err
	}
	result, err = tx.Exec(
		`UPDATE bridge_operations SET status = 'sent', result_message = 'Message revoked', whatsapp_message_id = ?, updated_at = CURRENT_TIMESTAMP
		 WHERE idempotency_key = ? AND status = 'pending'`,
		sourceMessageID, key,
	)
	if err != nil {
		return err
	}
	rows, err = result.RowsAffected()
	if err != nil {
		return err
	}
	if rows != 1 {
		return errors.New("bridge operation is not pending")
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	store.publishAgentEventWithSeq("revoke", targetMessageID, chatJID, actorJID, occurredAt, revokeSeq)
	return nil
}

func messageMutationTarget(msg *events.Message) (string, string) {
	if msg == nil {
		return "", ""
	}
	for _, candidate := range []*waProto.Message{msg.RawMessage, msg.Message} {
		if candidate == nil {
			continue
		}
		if reaction := candidate.GetReactionMessage(); reaction != nil && reaction.GetKey() != nil {
			return "reaction", reaction.GetKey().GetID()
		}
		if protocol := candidate.GetProtocolMessage(); protocol != nil && protocol.GetKey() != nil {
			switch protocol.GetType() {
			case waProto.ProtocolMessage_REVOKE:
				return "revoke", protocol.GetKey().GetID()
			case waProto.ProtocolMessage_MESSAGE_EDIT:
				return "edit", protocol.GetKey().GetID()
			}
		}
	}
	if msg.IsEdit || msg.Info.Edit == types.EditAttributeMessageEdit {
		if protocol := msg.RawMessage.GetProtocolMessage(); protocol != nil && protocol.GetKey() != nil {
			return "edit", protocol.GetKey().GetID()
		}
	}
	if msg.Info.Edit == types.EditAttributeSenderRevoke || msg.Info.Edit == types.EditAttributeAdminRevoke {
		if protocol := msg.RawMessage.GetProtocolMessage(); protocol != nil && protocol.GetKey() != nil {
			return "revoke", protocol.GetKey().GetID()
		}
	}
	return "", ""
}

func (store *MessageStore) applyMessageMutation(msg *events.Message) (bool, error) {
	kind, targetID := messageMutationTarget(msg)
	if kind == "" || targetID == "" {
		return false, nil
	}
	chatJID := msg.Info.Chat.String()
	actorJID := msg.Info.Sender.String()
	value := ""
	if kind == "edit" {
		value = extractTextContent(msg.Message)
	} else if kind == "reaction" {
		for _, candidate := range []*waProto.Message{msg.RawMessage, msg.Message} {
			if candidate != nil && candidate.GetReactionMessage() != nil {
				value = candidate.GetReactionMessage().GetText()
				break
			}
		}
	}
	mutationTime := msg.Info.Timestamp.UTC()
	tx, err := store.db.Begin()
	if err != nil {
		return true, err
	}
	defer tx.Rollback()
	switch kind {
	case "edit":
		_, err = tx.Exec(
			`UPDATE messages SET content = ?, edited_at = ? WHERE id = ? AND chat_jid = ?`,
			value, mutationTime, targetID, chatJID,
		)
	case "revoke":
		_, err = tx.Exec(
			`UPDATE messages SET deleted_at = ? WHERE id = ? AND chat_jid = ?`,
			mutationTime, targetID, chatJID,
		)
	case "reaction":
		if value == "" {
			_, err = tx.Exec(
				`DELETE FROM message_reactions WHERE target_message_id = ? AND chat_jid = ? AND actor_jid = ?`,
				targetID, chatJID, actorJID,
			)
		} else {
			_, err = tx.Exec(
				`INSERT INTO message_reactions(target_message_id, chat_jid, actor_jid, emoji, updated_at)
				 VALUES (?, ?, ?, ?, ?)
				 ON CONFLICT(target_message_id, chat_jid, actor_jid)
				 DO UPDATE SET emoji = excluded.emoji, updated_at = excluded.updated_at`,
				targetID, chatJID, actorJID, value, mutationTime,
			)
		}
	}
	if err != nil {
		return true, err
	}
	_, err = tx.Exec(
		`INSERT OR IGNORE INTO message_events
		 (event_kind, target_message_id, chat_jid, actor_jid, value, source_message_id, occurred_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?)`,
		kind, targetID, chatJID, actorJID, value, string(msg.Info.ID), mutationTime,
	)
	if err != nil {
		return true, err
	}
	dedupeKey := fmt.Sprintf("mutation:%s:%s:%s:%s:%s", kind, chatJID, targetID, actorJID, msg.Info.ID)
	mutSeq, err := recordAgentEventSeq(tx, kind, targetID, chatJID, actorJID, mutationTime, dedupeKey)
	if err != nil {
		return true, err
	}
	if err = tx.Commit(); err != nil {
		return true, err
	}
	store.publishAgentEventWithSeq(kind, targetID, chatJID, actorJID, msg.Info.Timestamp, mutSeq)
	return true, nil
}

// Get messages from a chat
func (store *MessageStore) GetMessages(chatJID string, limit int) ([]Message, error) {
	rows, err := store.db.Query(
		`SELECT COALESCE(sender, ''), COALESCE(content, ''), timestamp, is_from_me, COALESCE(media_type, ''), COALESCE(filename, '')
		 FROM messages WHERE chat_jid = ? ORDER BY `+sqlTimestampJulianExpr("timestamp")+` DESC, rowid DESC LIMIT ?`,
		chatJID, limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	var messages []Message
	for rows.Next() {
		var msg Message
		var timestamp time.Time
		err := rows.Scan(&msg.Sender, &msg.Content, &timestamp, &msg.IsFromMe, &msg.MediaType, &msg.Filename)
		if err != nil {
			return nil, err
		}
		msg.Time = timestamp
		messages = append(messages, msg)
	}

	return messages, nil
}

// Get all chats
func (store *MessageStore) GetChats() (map[string]time.Time, error) {
	rows, err := store.db.Query("SELECT jid, last_message_time FROM chats ORDER BY last_message_time DESC")
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	chats := make(map[string]time.Time)
	for rows.Next() {
		var jid string
		var lastMessageTime time.Time
		err := rows.Scan(&jid, &lastMessageTime)
		if err != nil {
			return nil, err
		}
		chats[jid] = lastMessageTime
	}

	return chats, nil
}

// Extract text content from a message
func extractTextContent(msg *waProto.Message) string {
	msg, _, _ = unwrapWhatsAppMessage(msg)
	if msg == nil {
		return ""
	}

	// Try to get text content
	if text := msg.GetConversation(); text != "" {
		return text
	} else if extendedText := msg.GetExtendedTextMessage(); extendedText != nil && extendedText.GetText() != "" {
		return extendedText.GetText()
	} else if editedMsg := msg.GetEditedMessage(); editedMsg != nil && editedMsg.GetMessage() != nil {
		return extractTextContent(editedMsg.GetMessage())
	} else if protoMsg := msg.GetProtocolMessage(); protoMsg != nil && protoMsg.GetEditedMessage() != nil {
		return extractTextContent(protoMsg.GetEditedMessage())
	} else if img := msg.GetImageMessage(); img != nil && img.GetCaption() != "" {
		return img.GetCaption()
	} else if vid := msg.GetVideoMessage(); vid != nil && vid.GetCaption() != "" {
		return vid.GetCaption()
	} else if doc := msg.GetDocumentMessage(); doc != nil && doc.GetCaption() != "" {
		return doc.GetCaption()
	}

	return ""
}

// SendMessageResponse represents the response for the send message API
type SendMessageResponse struct {
	Success        bool   `json:"success"`
	Message        string `json:"message"`
	DeliveryStatus string `json:"delivery_status,omitempty"`
	IdempotencyKey string `json:"idempotency_key,omitempty"`
	MessageID      string `json:"message_id,omitempty"`
}

// SendMessageRequest represents the request body for the send message API
type SendMessageRequest struct {
	Recipient      string `json:"recipient"`
	Message        string `json:"message"`
	MediaPath      string `json:"media_path,omitempty"`
	IdempotencyKey string `json:"idempotency_key,omitempty"`
}

type ReplyMessageRequest struct {
	ChatJID         string `json:"chat_jid"`
	Message         string `json:"message"`
	QuotedMessageID string `json:"quoted_message_id"`
	QuotedSenderJID string `json:"quoted_sender_jid"`
	QuotedText      string `json:"quoted_text,omitempty"`
	IdempotencyKey  string `json:"idempotency_key"`
}

type EditMessageRequest struct {
	ChatJID        string `json:"chat_jid"`
	MessageID      string `json:"message_id"`
	Message        string `json:"message"`
	IdempotencyKey string `json:"idempotency_key"`
}

type StarMessageRequest struct {
	ChatJID        string `json:"chat_jid"`
	MessageID      string `json:"message_id"`
	SenderJID      string `json:"sender_jid"`
	FromMe         bool   `json:"from_me"`
	Starred        bool   `json:"starred"`
	IdempotencyKey string `json:"idempotency_key"`
}

type ChatStateRequest struct {
	ChatJID         string `json:"chat_jid"`
	State           bool   `json:"state"`
	DurationSeconds int64  `json:"duration_seconds,omitempty"`
	IdempotencyKey  string `json:"idempotency_key"`
}

type GroupActionRequest struct {
	Action            string   `json:"action"`
	GroupJID          string   `json:"group_jid,omitempty"`
	Name              string   `json:"name,omitempty"`
	Description       string   `json:"description,omitempty"`
	PhotoPath         string   `json:"photo_path,omitempty"`
	Participants      []string `json:"participants,omitempty"`
	ParticipantAction string   `json:"participant_action,omitempty"`
	Enabled           bool     `json:"enabled,omitempty"`
	MemberAddMode     string   `json:"member_add_mode,omitempty"`
	InviteCode        string   `json:"invite_code,omitempty"`
	Decision          string   `json:"decision,omitempty"`
	ChildGroupJID     string   `json:"child_group_jid,omitempty"`
	IsCommunity       bool     `json:"is_community,omitempty"`
	ParentJID         string   `json:"parent_jid,omitempty"`
	IdempotencyKey    string   `json:"idempotency_key"`
}

type AccountActionRequest struct {
	Action          string `json:"action"`
	Text            string `json:"text,omitempty"`
	PrivacyType     string `json:"privacy_type,omitempty"`
	PrivacyValue    string `json:"privacy_value,omitempty"`
	DurationSeconds int64  `json:"duration_seconds,omitempty"`
	UserJID         string `json:"user_jid,omitempty"`
	BlockAction     string `json:"block_action,omitempty"`
	IdempotencyKey  string `json:"idempotency_key"`
}

type RichMessageRequest struct {
	Action             string   `json:"action"`
	Recipient          string   `json:"recipient"`
	Question           string   `json:"question,omitempty"`
	Options            []string `json:"options,omitempty"`
	SelectableCount    int      `json:"selectable_count,omitempty"`
	DisplayName        string   `json:"display_name,omitempty"`
	VCard              string   `json:"vcard,omitempty"`
	Latitude           float64  `json:"latitude,omitempty"`
	Longitude          float64  `json:"longitude,omitempty"`
	LocationName       string   `json:"location_name,omitempty"`
	Address            string   `json:"address,omitempty"`
	StickerPath        string   `json:"sticker_path,omitempty"`
	Animated           bool     `json:"animated,omitempty"`
	SourceChatJID      string   `json:"source_chat_jid,omitempty"`
	SourceMessageID    string   `json:"source_message_id,omitempty"`
	SourceSenderJID    string   `json:"source_sender_jid,omitempty"`
	Caption            string   `json:"caption,omitempty"`
	EventName          string   `json:"event_name,omitempty"`
	EventDescription   string   `json:"event_description,omitempty"`
	EventStartTime     int64    `json:"event_start_time,omitempty"`
	EventEndTime       int64    `json:"event_end_time,omitempty"`
	EventJoinLink      string   `json:"event_join_link,omitempty"`
	ExtraGuestsAllowed bool     `json:"extra_guests_allowed,omitempty"`
	IsCanceled         bool     `json:"is_canceled,omitempty"`
	IdempotencyKey     string   `json:"idempotency_key"`
}

type ChannelActionRequest struct {
	Action          string `json:"action"`
	ChannelJID      string `json:"channel_jid"`
	Muted           bool   `json:"muted,omitempty"`
	ServerID        int    `json:"server_id,omitempty"`
	ServerIDs       []int  `json:"server_ids,omitempty"`
	Reaction        string `json:"reaction,omitempty"`
	ReactionMessage string `json:"reaction_message_id,omitempty"`
	IdempotencyKey  string `json:"idempotency_key"`
}

type StatusActionRequest struct {
	Action         string `json:"action"`
	MessageID      string `json:"message_id,omitempty"`
	SenderJID      string `json:"sender_jid,omitempty"`
	Reaction       string `json:"reaction,omitempty"`
	Text           string `json:"text,omitempty"`
	BackgroundARGB uint32 `json:"background_argb,omitempty"`
	Font           int32  `json:"font,omitempty"`
	IdempotencyKey string `json:"idempotency_key"`
}

type RejectCallRequest struct {
	CallID         string `json:"call_id"`
	CallerJID      string `json:"caller_jid"`
	IdempotencyKey string `json:"idempotency_key"`
}

func validateRejectCallRequest(req RejectCallRequest) error {
	if strings.TrimSpace(req.CallID) == "" || len(req.CallID) > 256 || strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("bounded call ID and idempotency key are required")
	}
	_, err := parseUserJID(req.CallerJID, "caller")
	return err
}

func validateStatusActionRequest(req StatusActionRequest) error {
	if strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("idempotency key is required")
	}
	if req.Action == "post_text" {
		trimmed := strings.TrimSpace(req.Text)
		if trimmed == "" || len(trimmed) > 700 {
			return errors.New("Status post text must contain 1 to 700 characters")
		}
		return nil
	}
	if req.Action != "view" && req.Action != "react" {
		return errors.New("unsupported Status action")
	}
	if strings.TrimSpace(req.MessageID) == "" {
		return errors.New("message ID is required")
	}
	if _, err := parseUserJID(req.SenderJID, "Status sender"); err != nil {
		return err
	}
	if len(req.Reaction) > 32 {
		return errors.New("Status reaction is too long")
	}
	return nil
}

func parseChannelJID(value string) (types.JID, error) {
	jid, err := parseRequiredJID(value, "channel")
	if err != nil || jid.Server != types.NewsletterServer {
		return types.EmptyJID, errors.New("invalid channel JID")
	}
	return jid, nil
}

func validateChannelActionRequest(req ChannelActionRequest) error {
	if _, err := parseChannelJID(req.ChannelJID); err != nil {
		return err
	}
	if strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("idempotency key is required")
	}
	switch req.Action {
	case "follow", "unfollow", "mute", "subscribe":
		return nil
	case "view":
		if len(req.ServerIDs) == 0 || len(req.ServerIDs) > 100 {
			return errors.New("view requires between 1 and 100 positive server IDs")
		}
		seen := map[int]bool{}
		for _, id := range req.ServerIDs {
			if id <= 0 || seen[id] {
				return errors.New("view server IDs must be positive and unique")
			}
			seen[id] = true
		}
		return nil
	case "react":
		if req.ServerID <= 0 || len(req.Reaction) > 32 || len(req.ReactionMessage) > 128 {
			return errors.New("reaction requires a positive server ID and bounded reaction identity")
		}
		return nil
	default:
		return errors.New("unsupported channel action")
	}
}

func publicNewsletterMetadata(item *types.NewsletterMetadata) map[string]interface{} {
	if item == nil {
		return nil
	}
	result := map[string]interface{}{
		"jid":                item.ID.String(),
		"state":              item.State.Type,
		"name":               item.ThreadMeta.Name.Text,
		"description":        item.ThreadMeta.Description.Text,
		"subscriber_count":   item.ThreadMeta.SubscriberCount,
		"verification_state": item.ThreadMeta.VerificationState,
		"reaction_mode":      item.ThreadMeta.Settings.ReactionCodes.Value,
		"has_picture":        item.ThreadMeta.Picture != nil,
	}
	if item.ViewerMeta != nil {
		result["viewer_role"] = item.ViewerMeta.Role
		result["muted"] = item.ViewerMeta.Mute == types.NewsletterMuteOn
	}
	return result
}

func publicNewsletterMessages(messages []*types.NewsletterMessage) []map[string]interface{} {
	result := make([]map[string]interface{}, 0, len(messages))
	for _, item := range messages {
		if item == nil {
			continue
		}
		entry := map[string]interface{}{
			"server_id":       item.MessageServerID,
			"message_id":      item.MessageID,
			"type":            item.Type,
			"timestamp":       item.Timestamp,
			"views_count":     item.ViewsCount,
			"reaction_counts": item.ReactionCounts,
		}
		if item.Message != nil {
			entry["content"] = extractTextContent(item.Message)
			mediaType, filename, _, _, _, _, _ := extractMediaInfo(item.Message)
			entry["media_type"] = mediaType
			entry["filename"] = filename
		}
		result = append(result, entry)
	}
	return result
}

func validateRichMessageRequest(req RichMessageRequest) error {
	if _, err := parseRequiredJID(req.Recipient, "recipient"); err != nil {
		return err
	}
	if strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("idempotency key is required")
	}
	switch req.Action {
	case "poll":
		if strings.TrimSpace(req.Question) == "" || len(req.Question) > 255 || len(req.Options) < 2 || len(req.Options) > 12 {
			return errors.New("poll requires a question and 2 to 12 options")
		}
		seen := map[string]bool{}
		for _, option := range req.Options {
			option = strings.TrimSpace(option)
			if option == "" || len(option) > 100 || seen[option] {
				return errors.New("poll options must be unique and contain 1 to 100 characters")
			}
			seen[option] = true
		}
		if req.SelectableCount < 1 || req.SelectableCount > len(req.Options) {
			return errors.New("selectable count must be between 1 and the option count")
		}
	case "poll_vote":
		if len(req.Options) == 0 || len(req.Options) > 12 || strings.TrimSpace(req.SourceMessageID) == "" {
			return errors.New("poll vote requires source message ID and selected options")
		}
		sourceChatJID, err := parseRequiredJID(req.SourceChatJID, "source chat")
		if err != nil {
			return err
		}
		recipientJID, _ := parseRequiredJID(req.Recipient, "recipient")
		if recipientJID.String() != sourceChatJID.String() {
			return errors.New("poll vote recipient must match the source poll chat")
		}
		if _, err := parseUserJID(req.SourceSenderJID, "poll sender"); err != nil {
			return err
		}
		seen := map[string]bool{}
		for _, option := range req.Options {
			option = strings.TrimSpace(option)
			if option == "" || len(option) > 100 || seen[option] {
				return errors.New("poll vote options must be unique and contain 1 to 100 characters")
			}
			seen[option] = true
		}
	case "contact":
		if strings.TrimSpace(req.DisplayName) == "" || len(req.DisplayName) > 200 || len(req.VCard) > 16384 || !strings.Contains(req.VCard, "BEGIN:VCARD") || !strings.Contains(req.VCard, "END:VCARD") {
			return errors.New("contact requires a bounded display name and complete vCard")
		}
	case "location":
		if req.Latitude < -90 || req.Latitude > 90 || req.Longitude < -180 || req.Longitude > 180 || len(req.LocationName) > 300 || len(req.Address) > 500 {
			return errors.New("location coordinates or labels are invalid")
		}
	case "sticker":
		if !filepath.IsAbs(req.StickerPath) {
			return errors.New("sticker path must be absolute")
		}
	case "forward_text", "forward_media":
		if strings.TrimSpace(req.SourceMessageID) == "" {
			return errors.New("forward requires a source message ID")
		}
		if _, err := parseRequiredJID(req.SourceChatJID, "source chat"); err != nil {
			return err
		}
	case "event":
		if strings.TrimSpace(req.EventName) == "" || len(req.EventName) > 200 || req.EventStartTime <= 0 {
			return errors.New("event requires a bounded name and positive start_time unix timestamp")
		}
		if req.EventEndTime > 0 && req.EventEndTime < req.EventStartTime {
			return errors.New("event end_time must not precede start_time")
		}
	default:
		return errors.New("unsupported rich message action")
	}
	return nil
}

var allowedPrivacyValues = map[string]map[string]bool{
	"groupadd":     {"all": true, "contacts": true, "contact_blacklist": true, "none": true},
	"last":         {"all": true, "contacts": true, "contact_blacklist": true, "none": true},
	"status":       {"all": true, "contacts": true, "contact_blacklist": true, "none": true},
	"profile":      {"all": true, "contacts": true, "contact_blacklist": true, "none": true},
	"readreceipts": {"all": true, "none": true},
	"online":       {"all": true, "match_last_seen": true},
	"calladd":      {"all": true, "known": true},
	"messages":     {"all": true, "contacts": true},
	"defense":      {"on_standard": true, "off": true},
	"stickers":     {"contacts": true, "contact_allowlist": true, "none": true},
}

func parseUserJID(value, label string) (types.JID, error) {
	jid, err := parseRequiredJID(value, label)
	if err != nil || (jid.Server != types.DefaultUserServer && jid.Server != types.HiddenUserServer) {
		return types.EmptyJID, fmt.Errorf("invalid %s user JID", label)
	}
	return jid, nil
}

func storedSenderMatchesJID(stored string, jid types.JID) bool {
	stored = strings.TrimSpace(stored)
	if stored == jid.User || stored == jid.String() {
		return true
	}
	parsed, err := types.ParseJID(stored)
	return err == nil && parsed.User != "" && parsed.User == jid.User
}

func normalizeRegistrationPhone(value string) (string, error) {
	value = strings.TrimSpace(value)
	digits := strings.TrimPrefix(value, "+")
	if len(digits) < 7 || len(digits) > 15 {
		return "", errors.New("phone number must contain 7 to 15 international digits")
	}
	for _, character := range digits {
		if character < '0' || character > '9' {
			return "", errors.New("phone number must contain international digits only")
		}
	}
	return "+" + digits, nil
}

func validateAccountActionRequest(req AccountActionRequest) error {
	if strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("idempotency key is required")
	}
	switch req.Action {
	case "set_about":
		if len(req.Text) > 139 {
			return errors.New("About text must be at most 139 characters")
		}
	case "set_display_name":
		if strings.TrimSpace(req.Text) == "" || len(req.Text) > 100 {
			return errors.New("display name must contain between 1 and 100 characters")
		}
	case "reset_contact_qr":
	case "set_privacy":
		values, ok := allowedPrivacyValues[req.PrivacyType]
		if !ok || !values[req.PrivacyValue] {
			return errors.New("privacy type and value are not a supported combination")
		}
	case "set_disappearing_timer":
		if req.DurationSeconds != 0 && req.DurationSeconds != 86400 && req.DurationSeconds != 604800 && req.DurationSeconds != 7776000 {
			return errors.New("disappearing timer must be 0, 86400, 604800, or 7776000 seconds")
		}
	case "update_blocklist":
		if req.BlockAction != "block" && req.BlockAction != "unblock" {
			return errors.New("block action must be block or unblock")
		}
		_, err := parseUserJID(req.UserJID, "blocklist target")
		return err
	default:
		return errors.New("unsupported account action")
	}
	return nil
}

func publicVerifiedName(value *types.VerifiedName) interface{} {
	if value == nil {
		return nil
	}
	name := ""
	if value.Details != nil {
		name = value.Details.GetVerifiedName()
	}
	return map[string]interface{}{"name": name, "level": value.VerifiedLevel}
}

var allowedGroupActions = map[string]bool{
	"create": true, "leave": true, "participants": true,
	"set_name": true, "set_description": true, "set_photo": true,
	"set_announce": true, "set_locked": true, "set_join_approval": true,
	"set_member_add": true, "reset_invite": true, "join_invite": true,
	"decide_join_requests": true, "link_community": true, "unlink_community": true,
}

func parseRequiredJID(value, label string) (types.JID, error) {
	jid, err := types.ParseJID(strings.TrimSpace(value))
	if err != nil || jid.User == "" || jid.Server == "" {
		return types.EmptyJID, fmt.Errorf("invalid %s JID", label)
	}
	return jid, nil
}

func parseGroupJID(value, label string) (types.JID, error) {
	jid, err := parseRequiredJID(value, label)
	if err != nil || jid.Server != types.GroupServer {
		return types.EmptyJID, fmt.Errorf("invalid %s group JID", label)
	}
	return jid, nil
}

func parseParticipantJIDs(values []string) ([]types.JID, error) {
	if len(values) == 0 || len(values) > 1024 {
		return nil, errors.New("participants must contain between 1 and 1024 JIDs")
	}
	seen := make(map[string]bool, len(values))
	result := make([]types.JID, 0, len(values))
	for _, value := range values {
		jid, err := parseRequiredJID(value, "participant")
		if err != nil {
			return nil, err
		}
		if jid.Server != types.DefaultUserServer && jid.Server != types.HiddenUserServer {
			return nil, errors.New("participant JID must identify a WhatsApp user")
		}
		canonical := jid.String()
		if !seen[canonical] {
			seen[canonical] = true
			result = append(result, jid)
		}
	}
	return result, nil
}

func validateGroupActionRequest(req GroupActionRequest) error {
	if !allowedGroupActions[req.Action] || strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("supported action and idempotency key are required")
	}
	if req.Action != "create" && req.Action != "join_invite" {
		if _, err := parseGroupJID(req.GroupJID, "group"); err != nil {
			return err
		}
	}
	switch req.Action {
	case "create":
		if strings.TrimSpace(req.Name) == "" || len(req.Name) > 100 {
			return errors.New("group name must contain between 1 and 100 characters")
		}
		if _, err := parseParticipantJIDs(req.Participants); err != nil {
			return err
		}
		if req.ParentJID != "" {
			if _, err := parseGroupJID(req.ParentJID, "parent"); err != nil {
				return err
			}
		}
	case "participants":
		if req.ParticipantAction != "add" && req.ParticipantAction != "remove" && req.ParticipantAction != "promote" && req.ParticipantAction != "demote" {
			return errors.New("participant action must be add, remove, promote, or demote")
		}
		_, err := parseParticipantJIDs(req.Participants)
		return err
	case "set_name":
		if strings.TrimSpace(req.Name) == "" || len(req.Name) > 100 {
			return errors.New("group name must contain between 1 and 100 characters")
		}
	case "set_description":
		if len(req.Description) > 4096 {
			return errors.New("group description is too long")
		}
	case "set_photo":
		if req.PhotoPath != "" && !filepath.IsAbs(req.PhotoPath) {
			return errors.New("group photo path must be absolute")
		}
	case "set_member_add":
		if req.MemberAddMode != "admin_add" && req.MemberAddMode != "all_member_add" {
			return errors.New("member add mode must be admin_add or all_member_add")
		}
	case "reset_invite", "join_invite":
		if strings.TrimSpace(req.InviteCode) == "" && req.Action == "join_invite" {
			return errors.New("invite code is required")
		}
	case "decide_join_requests":
		if req.Decision != "approve" && req.Decision != "reject" {
			return errors.New("decision must be approve or reject")
		}
		_, err := parseParticipantJIDs(req.Participants)
		return err
	case "link_community", "unlink_community":
		_, err := parseGroupJID(req.ChildGroupJID, "child")
		return err
	}
	return nil
}

func validateMutationIdentity(chatJID, idempotencyKey string) (types.JID, error) {
	if strings.TrimSpace(chatJID) == "" || strings.TrimSpace(idempotencyKey) == "" {
		return types.EmptyJID, errors.New("chat JID and idempotency key are required")
	}
	jid, err := types.ParseJID(chatJID)
	if err != nil || jid.IsEmpty() || jid.User == "" || jid.Server == "" {
		return types.EmptyJID, errors.New("invalid chat JID")
	}
	return jid, nil
}

func buildReplyMessage(req ReplyMessageRequest) (*waProto.Message, error) {
	if strings.TrimSpace(req.Message) == "" || strings.TrimSpace(req.QuotedMessageID) == "" || strings.TrimSpace(req.QuotedSenderJID) == "" {
		return nil, errors.New("message, quoted message ID, and quoted sender JID are required")
	}
	quotedSender, err := types.ParseJID(req.QuotedSenderJID)
	if err != nil || quotedSender.User == "" || quotedSender.Server == "" {
		return nil, errors.New("invalid quoted sender JID")
	}
	quoted := &waProto.Message{}
	if req.QuotedText != "" {
		quoted.Conversation = proto.String(req.QuotedText)
	}
	return &waProto.Message{ExtendedTextMessage: &waProto.ExtendedTextMessage{
		Text: proto.String(req.Message),
		ContextInfo: &waProto.ContextInfo{
			StanzaID:      proto.String(req.QuotedMessageID),
			Participant:   proto.String(req.QuotedSenderJID),
			QuotedMessage: quoted,
			RemoteJID:     proto.String(req.ChatJID),
		},
	}}, nil
}

func writeOperationReplay(w http.ResponseWriter, status, priorMessage, key, messageID string) bool {
	w.Header().Set("Content-Type", "application/json")
	switch status {
	case "sent":
		json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: priorMessage, DeliveryStatus: "sent", IdempotencyKey: key, MessageID: messageID})
	case "failed":
		w.WriteHeader(http.StatusUnprocessableEntity)
		json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: priorMessage, DeliveryStatus: "failed", IdempotencyKey: key, MessageID: messageID})
	default:
		w.WriteHeader(http.StatusConflict)
		json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: "Prior operation outcome is ambiguous; automatic retry blocked", DeliveryStatus: "ambiguous", IdempotencyKey: key, MessageID: messageID})
	}
	return true
}

type outboundSendResult struct {
	MessageID string
	Recipient types.JID
	Message   *waProto.Message
	Timestamp time.Time
}

type ambiguousOutboundSendError struct {
	err error
}

func (err *ambiguousOutboundSendError) Error() string {
	return err.err.Error()
}

type outboundMediaDescriptor struct {
	MediaType whatsmeow.MediaType
	MIMEType  string
	FileName  string
}

func describeOutboundMedia(path string) (outboundMediaDescriptor, error) {
	fileName := filepath.Base(strings.TrimSpace(path))
	if fileName == "" || fileName == "." || fileName == string(filepath.Separator) {
		return outboundMediaDescriptor{}, errors.New("media filename is unavailable")
	}
	extension := strings.ToLower(filepath.Ext(fileName))
	descriptor := outboundMediaDescriptor{MediaType: whatsmeow.MediaDocument, MIMEType: "application/octet-stream", FileName: fileName}
	switch extension {
	case ".jpg", ".jpeg":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaImage, "image/jpeg"
	case ".png":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaImage, "image/png"
	case ".gif":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaImage, "image/gif"
	case ".webp":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaImage, "image/webp"
	case ".ogg":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaAudio, "audio/ogg; codecs=opus"
	case ".mp4":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaVideo, "video/mp4"
	case ".avi":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaVideo, "video/avi"
	case ".mov":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaVideo, "video/quicktime"
	case ".mkv":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaVideo, "video/x-matroska"
	case ".m4v":
		descriptor.MediaType, descriptor.MIMEType = whatsmeow.MediaVideo, "video/mp4"
	case ".heic":
		descriptor.MIMEType = "image/heic"
	case ".heif":
		descriptor.MIMEType = "image/heif"
	case ".mp3":
		descriptor.MIMEType = "audio/mpeg"
	case ".wav":
		descriptor.MIMEType = "audio/wav"
	case ".m4a":
		descriptor.MIMEType = "audio/mp4"
	case ".aac":
		descriptor.MIMEType = "audio/aac"
	case ".md":
		descriptor.MIMEType = "text/markdown"
	case ".yml", ".yaml":
		descriptor.MIMEType = "text/yaml"
	case ".pdf":
		descriptor.MIMEType = "application/pdf"
	case ".txt":
		descriptor.MIMEType = "text/plain"
	case ".csv":
		descriptor.MIMEType = "text/csv"
	case ".json":
		descriptor.MIMEType = "application/json"
	case ".rtf":
		descriptor.MIMEType = "application/rtf"
	case ".zip":
		descriptor.MIMEType = "application/zip"
	case ".doc":
		descriptor.MIMEType = "application/msword"
	case ".docx":
		descriptor.MIMEType = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
	case ".xls":
		descriptor.MIMEType = "application/vnd.ms-excel"
	case ".xlsx":
		descriptor.MIMEType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
	case ".ppt":
		descriptor.MIMEType = "application/vnd.ms-powerpoint"
	case ".pptx":
		descriptor.MIMEType = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
	case ".odt":
		descriptor.MIMEType = "application/vnd.oasis.opendocument.text"
	case ".ods":
		descriptor.MIMEType = "application/vnd.oasis.opendocument.spreadsheet"
	case ".odp":
		descriptor.MIMEType = "application/vnd.oasis.opendocument.presentation"
	}
	return descriptor, nil
}

func buildDocumentMessage(descriptor outboundMediaDescriptor, caption string, upload whatsmeow.UploadResponse) *waProto.DocumentMessage {
	return &waProto.DocumentMessage{
		Title:         proto.String(descriptor.FileName),
		FileName:      proto.String(descriptor.FileName),
		Caption:       proto.String(caption),
		Mimetype:      proto.String(descriptor.MIMEType),
		URL:           &upload.URL,
		DirectPath:    &upload.DirectPath,
		MediaKey:      upload.MediaKey,
		FileEncSHA256: upload.FileEncSHA256,
		FileSHA256:    upload.FileSHA256,
		FileLength:    &upload.FileLength,
	}
}

func readMutationFile(path string, maxBytes int64) ([]byte, string, error) {
	if !filepath.IsAbs(path) {
		return nil, "", errors.New("mutation file path must be absolute")
	}
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() {
		return nil, "", errors.New("mutation file must be a readable regular file")
	}
	if maxBytes > 0 && info.Size() > maxBytes {
		return nil, "", fmt.Errorf("mutation file exceeds %d bytes", maxBytes)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, "", fmt.Errorf("failed to read mutation file: %w", err)
	}
	digest := sha256.Sum256(data)
	return data, hex.EncodeToString(digest[:]), nil
}

func parseOutboundRecipientJID(recipient string) (types.JID, error) {
	trimmed := strings.TrimSpace(recipient)
	if trimmed == "" {
		return types.EmptyJID, errors.New("recipient is required")
	}
	if strings.Contains(trimmed, "@") {
		parsed, err := types.ParseJID(trimmed)
		if err != nil {
			return types.EmptyJID, fmt.Errorf("error parsing JID: %w", err)
		}
		if parsed.User == "" || parsed.Server == "" {
			return types.EmptyJID, errors.New("invalid JID")
		}
		return parsed.ToNonAD(), nil
	}
	normalized, err := normalizePairingPhone(trimmed)
	if err != nil {
		return types.EmptyJID, err
	}
	return types.JID{User: normalized, Server: types.DefaultUserServer}, nil
}

// sendWhatsAppMessage returns the exact payload and acknowledgement needed to
// persist the accepted outbound message without reconstructing it later.
func sendWhatsAppMessage(client *whatsmeow.Client, recipient string, message string, mediaPath string, mediaData []byte, messageID types.MessageID) (*outboundSendResult, error) {
	if !client.IsConnected() {
		logger := waLog.Stdout("SendMsg", "INFO", true)
		logger.Infof("Client not connected, attempting reconnect...")
		if err := client.Connect(); err != nil && !client.IsConnected() {
			return nil, fmt.Errorf("not connected to WhatsApp: %w", err)
		}
		if !client.WaitForConnection(5*time.Second) && !client.IsConnected() {
			return nil, errors.New("not connected to WhatsApp after reconnect attempt")
		}
	}

	recipientJID, err := parseOutboundRecipientJID(recipient)
	if err != nil {
		return nil, err
	}

	msg := &waProto.Message{}

	// Check if we have media to send
	if mediaPath != "" {
		if mediaData == nil {
			return nil, errors.New("governed media payload is unavailable")
		}

		descriptor, err := describeOutboundMedia(mediaPath)
		if err != nil {
			return nil, err
		}

		// Upload media to WhatsApp servers
		uploadCtx, uploadCancel := outboundSendContext(90 * time.Second)
		resp, err := client.Upload(uploadCtx, mediaData, descriptor.MediaType)
		uploadCancel()
		if err != nil {
			return nil, fmt.Errorf("error uploading media: %w", err)
		}

		// Create the appropriate message type based on media type
		switch descriptor.MediaType {
		case whatsmeow.MediaImage:
			msg.ImageMessage = &waProto.ImageMessage{
				Caption:       proto.String(message),
				Mimetype:      proto.String(descriptor.MIMEType),
				URL:           &resp.URL,
				DirectPath:    &resp.DirectPath,
				MediaKey:      resp.MediaKey,
				FileEncSHA256: resp.FileEncSHA256,
				FileSHA256:    resp.FileSHA256,
				FileLength:    &resp.FileLength,
			}
		case whatsmeow.MediaAudio:
			// Handle ogg audio files
			var seconds uint32 = 30 // Default fallback
			var waveform []byte = nil

			// Try to analyze the ogg file
			if strings.Contains(descriptor.MIMEType, "ogg") {
				analyzedSeconds, analyzedWaveform, err := analyzeOggOpus(mediaData)
				if err == nil {
					seconds = analyzedSeconds
					waveform = analyzedWaveform
				} else {
					return nil, fmt.Errorf("failed to analyze Ogg Opus file: %w", err)
				}
			} else {
				fmt.Printf("Not an Ogg Opus file: %s\n", descriptor.MIMEType)
			}

			msg.AudioMessage = &waProto.AudioMessage{
				Mimetype:      proto.String(descriptor.MIMEType),
				URL:           &resp.URL,
				DirectPath:    &resp.DirectPath,
				MediaKey:      resp.MediaKey,
				FileEncSHA256: resp.FileEncSHA256,
				FileSHA256:    resp.FileSHA256,
				FileLength:    &resp.FileLength,
				Seconds:       proto.Uint32(seconds),
				PTT:           proto.Bool(true),
				Waveform:      waveform,
			}
		case whatsmeow.MediaVideo:
			msg.VideoMessage = &waProto.VideoMessage{
				Caption:       proto.String(message),
				Mimetype:      proto.String(descriptor.MIMEType),
				URL:           &resp.URL,
				DirectPath:    &resp.DirectPath,
				MediaKey:      resp.MediaKey,
				FileEncSHA256: resp.FileEncSHA256,
				FileSHA256:    resp.FileSHA256,
				FileLength:    &resp.FileLength,
			}
		case whatsmeow.MediaDocument:
			msg.DocumentMessage = buildDocumentMessage(descriptor, message, resp)
		}
	} else {
		msg.Conversation = proto.String(message)
	}

	// Send message
	sendCtx, sendCancel := outboundSendContext(90 * time.Second)
	sendResponse, err := client.SendMessage(sendCtx, recipientJID, msg, whatsmeow.SendRequestExtra{ID: messageID})
	sendCancel()

	if err != nil {
		return nil, &ambiguousOutboundSendError{err: fmt.Errorf("error sending message: %w", err)}
	}

	return &outboundSendResult{
		MessageID: string(sendResponse.ID), Recipient: recipientJID,
		Message: msg, Timestamp: sendResponse.Timestamp,
	}, nil
}

// Extract media info from a message
func extractMediaInfo(msg *waProto.Message) (mediaType string, filename string, url string, mediaKey []byte, fileSHA256 []byte, fileEncSHA256 []byte, fileLength uint64) {
	msg, _, _ = unwrapWhatsAppMessage(msg)
	if msg == nil {
		return "", "", "", nil, nil, nil, 0
	}

	// Check for image message
	if img := msg.GetImageMessage(); img != nil {
		return "image", "image_" + time.Now().Format("20060102_150405") + ".jpg",
			img.GetURL(), img.GetMediaKey(), img.GetFileSHA256(), img.GetFileEncSHA256(), img.GetFileLength()
	}

	// Check for video message
	if vid := msg.GetVideoMessage(); vid != nil {
		return "video", "video_" + time.Now().Format("20060102_150405") + ".mp4",
			vid.GetURL(), vid.GetMediaKey(), vid.GetFileSHA256(), vid.GetFileEncSHA256(), vid.GetFileLength()
	}

	// Check for audio message
	if aud := msg.GetAudioMessage(); aud != nil {
		return "audio", "audio_" + time.Now().Format("20060102_150405") + ".ogg",
			aud.GetURL(), aud.GetMediaKey(), aud.GetFileSHA256(), aud.GetFileEncSHA256(), aud.GetFileLength()
	}

	// Check for document message
	if doc := msg.GetDocumentMessage(); doc != nil {
		filename := doc.GetFileName()
		if filename == "" {
			filename = "document_" + time.Now().Format("20060102_150405")
		}
		return "document", filename,
			doc.GetURL(), doc.GetMediaKey(), doc.GetFileSHA256(), doc.GetFileEncSHA256(), doc.GetFileLength()
	}

	if sticker := msg.GetStickerMessage(); sticker != nil {
		return "sticker", "sticker_" + time.Now().Format("20060102_150405") + ".webp",
			sticker.GetURL(), sticker.GetMediaKey(), sticker.GetFileSHA256(), sticker.GetFileEncSHA256(), sticker.GetFileLength()
	}

	return "", "", "", nil, nil, nil, 0
}

func extractMediaDirectPath(msg *waProto.Message) string {
	msg, _, _ = unwrapWhatsAppMessage(msg)
	if msg == nil {
		return ""
	}
	switch {
	case msg.GetImageMessage() != nil:
		return strings.TrimSpace(msg.GetImageMessage().GetDirectPath())
	case msg.GetVideoMessage() != nil:
		return strings.TrimSpace(msg.GetVideoMessage().GetDirectPath())
	case msg.GetAudioMessage() != nil:
		return strings.TrimSpace(msg.GetAudioMessage().GetDirectPath())
	case msg.GetDocumentMessage() != nil:
		return strings.TrimSpace(msg.GetDocumentMessage().GetDirectPath())
	case msg.GetStickerMessage() != nil:
		return strings.TrimSpace(msg.GetStickerMessage().GetDirectPath())
	default:
		return ""
	}
}

// Handle regular incoming messages with media support
func handleMessage(client *whatsmeow.Client, messageStore *MessageStore, msg *events.Message, logger waLog.Logger) {
	// Save message to database
	chatJID := msg.Info.Chat.String()
	sender := msg.Info.Sender.User
	if handled, err := messageStore.applyMessageMutation(msg); handled {
		if err != nil {
			logger.Warnf("Failed to apply message mutation: %v", err)
		}
		return
	}

	// Get appropriate chat name (pass nil for conversation since we don't have one for regular messages)
	nameFallback := sender
	if !msg.Info.IsFromMe && !msg.Info.IsGroup && strings.TrimSpace(msg.Info.PushName) != "" {
		nameFallback = msg.Info.PushName
	}
	name := GetChatName(client, messageStore, msg.Info.Chat, chatJID, nil, nameFallback, logger)

	// Update chat in database with the message timestamp (keeps last message time updated)
	err := messageStore.StoreChat(chatJID, name, msg.Info.Timestamp)
	if err != nil {
		logger.Warnf("Failed to store chat: %v", err)
	}

	// Extract text content
	content := extractTextContent(msg.Message)
	semantics := extractMessageSemantics(msg.Message)
	enrichPollVoteSemantics(context.Background(), client, messageStore, msg, &semantics)
	if content == "" {
		content = semantics.SearchText
	}

	// Extract media info
	mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength := extractMediaInfo(msg.Message)

	// Skip if there's no content and no media
	if content == "" && mediaType == "" && semantics.Kind == "" {
		return
	}

	// Store message in database
	err = messageStore.StoreMessage(
		msg.Info.ID,
		chatJID,
		sender,
		content,
		msg.Info.Timestamp,
		msg.Info.IsFromMe,
		mediaType,
		filename,
		url,
		mediaKey,
		fileSHA256,
		fileEncSHA256,
		fileLength,
		semantics,
		true,
	)

	if err != nil {
		logger.Warnf("Failed to store message: %v", err)
		storeHealth.failed(messageStore, err)
	} else {
		storeMessageDirectPath(messageStore.db, msg.Info.ID, chatJID, extractMediaDirectPath(msg.Message))
		// Content, contact identifiers, and filenames belong in the governed
		// database, never in persistent service logs.
		logger.Infof("Stored live message (from_me=%t media=%t)", msg.Info.IsFromMe, mediaType != "")
		storeHealth.stored()
	}
}

// DownloadMediaRequest represents the request body for the download media API
type DownloadMediaRequest struct {
	MessageID string `json:"message_id"`
	ChatJID   string `json:"chat_jid"`
}

// DownloadMediaResponse represents the response for the download media API
type DownloadMediaResponse struct {
	Success   bool   `json:"success"`
	Message   string `json:"message"`
	Filename  string `json:"filename,omitempty"`
	Path      string `json:"path,omitempty"`
	ErrorCode string `json:"error_code,omitempty"`
	Retryable bool   `json:"retryable,omitempty"`
}

func classifyMediaDownloadError(err error) (code, message string, retryable bool) {
	switch {
	case errors.Is(err, whatsmeow.ErrMediaDownloadFailedWith403):
		return "media_access_denied", "WhatsApp media server denied the download", false
	case errors.Is(err, whatsmeow.ErrMediaDownloadFailedWith404), errors.Is(err, whatsmeow.ErrMediaDownloadFailedWith410):
		return "media_expired_or_unavailable", "WhatsApp media is no longer available at its stored path", false
	case errors.Is(err, whatsmeow.ErrInvalidMediaHMAC),
		errors.Is(err, whatsmeow.ErrInvalidMediaEncSHA256),
		errors.Is(err, whatsmeow.ErrInvalidMediaSHA256),
		errors.Is(err, whatsmeow.ErrInvalidUnencryptedMediaSHA256):
		return "media_integrity_failed", "Downloaded media failed cryptographic integrity verification", false
	case errors.Is(err, whatsmeow.ErrNotConnected),
		errors.Is(err, whatsmeow.ErrNotLoggedIn),
		errors.Is(err, whatsmeow.ErrIQTimedOut):
		return "media_bridge_not_connected", "WhatsApp bridge is reconnecting; wait until the session is connected and retry", true
	case errors.Is(err, context.DeadlineExceeded), errors.Is(err, context.Canceled):
		return "media_download_interrupted", "Media download was interrupted", true
	case err == nil:
		return "media_download_failed", "Media download failed", false
	default:
		return "media_download_failed", "Media download failed inside the local bridge", false
	}
}

// PresenceRequest represents request body for updating presence/typing
type PresenceRequest struct {
	Recipient string `json:"recipient"`
	Presence  string `json:"presence"`
}

// ReadReceiptRequest represents request body for marking messages as read
type ReadReceiptRequest struct {
	ChatJID    string   `json:"chat_jid"`
	MessageIDs []string `json:"message_ids"`
}

// ReactionRequest represents request body for emoji reactions
type ReactionRequest struct {
	Recipient      string `json:"recipient"`
	MessageID      string `json:"message_id"`
	Emoji          string `json:"emoji"`
	IdempotencyKey string `json:"idempotency_key"`
}

func validateReactionRequest(req ReactionRequest) error {
	if strings.TrimSpace(req.Recipient) == "" || strings.TrimSpace(req.MessageID) == "" || strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("recipient, message ID, and idempotency key are required")
	}
	return nil
}

func resolveReactionTargetSender(storedSender string, fromMe bool, chatJID types.JID, ownJID *types.JID) (types.JID, error) {
	if fromMe {
		if ownJID == nil || ownJID.IsEmpty() {
			return types.EmptyJID, errors.New("linked account identity is unavailable")
		}
		return *ownJID, nil
	}
	if strings.Contains(storedSender, "@") {
		jid, err := types.ParseJID(storedSender)
		if err == nil && !jid.IsEmpty() && jid.User != "" {
			return jid, nil
		}
		return types.EmptyJID, errors.New("stored reaction sender is invalid")
	}
	if chatJID.Server == types.DefaultUserServer || chatJID.Server == types.HiddenUserServer {
		return chatJID, nil
	}
	if strings.TrimSpace(storedSender) != "" {
		return types.JID{User: storedSender, Server: types.DefaultUserServer}, nil
	}
	return types.EmptyJID, errors.New("stored reaction sender is unavailable")
}

// RevokeRequest represents request body for revoking sent messages
type RevokeRequest struct {
	ChatJID        string `json:"chat_jid"`
	MessageID      string `json:"message_id"`
	IdempotencyKey string `json:"idempotency_key"`
}

func validateRevokeRequest(req RevokeRequest) error {
	if strings.TrimSpace(req.ChatJID) == "" || strings.TrimSpace(req.MessageID) == "" {
		return errors.New("chat JID and message ID are required")
	}
	if strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("idempotency key is required")
	}
	return nil
}

// RequestHistorySyncPayload represents request body for requesting older messages from phone
type RequestHistorySyncPayload struct {
	ChatJID   string `json:"chat_jid"`
	MessageID string `json:"message_id,omitempty"`
	Count     int    `json:"count,omitempty"`
}

// Store additional media info in the database
func (store *MessageStore) StoreMediaInfo(id, chatJID, url string, mediaKey, fileSHA256, fileEncSHA256 []byte, fileLength uint64) error {
	_, err := store.db.Exec(
		"UPDATE messages SET url = ?, media_key = ?, file_sha256 = ?, file_enc_sha256 = ?, file_length = ? WHERE id = ? AND chat_jid = ?",
		url, mediaKey, fileSHA256, fileEncSHA256, fileLength, id, chatJID,
	)
	return err
}

// Get media info from the database
func (store *MessageStore) GetMediaInfo(id, chatJID string) (string, string, string, []byte, []byte, []byte, uint64, error) {
	var mediaType, filename, url string
	var mediaKey, fileSHA256, fileEncSHA256 []byte
	var fileLength uint64

	err := store.db.QueryRow(
		`SELECT COALESCE(media_type, ''), COALESCE(filename, ''), COALESCE(url, ''),
		 media_key, file_sha256, file_enc_sha256, COALESCE(file_length, 0)
		 FROM messages WHERE id = ? AND chat_jid = ?`,
		id, chatJID,
	).Scan(&mediaType, &filename, &url, &mediaKey, &fileSHA256, &fileEncSHA256, &fileLength)

	return mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength, err
}

// MediaDownloader implements the whatsmeow.DownloadableMessage interface
type MediaDownloader struct {
	URL           string
	DirectPath    string
	MediaKey      []byte
	FileLength    uint64
	FileSHA256    []byte
	FileEncSHA256 []byte
	MediaType     whatsmeow.MediaType
}

// GetDirectPath implements the DownloadableMessage interface
func (d *MediaDownloader) GetDirectPath() string {
	return d.DirectPath
}

// GetURL implements the DownloadableMessage interface
func (d *MediaDownloader) GetURL() string {
	return d.URL
}

// GetMediaKey implements the DownloadableMessage interface
func (d *MediaDownloader) GetMediaKey() []byte {
	return d.MediaKey
}

// GetFileLength implements the DownloadableMessage interface
func (d *MediaDownloader) GetFileLength() uint64 {
	return d.FileLength
}

// GetFileSHA256 implements the DownloadableMessage interface
func (d *MediaDownloader) GetFileSHA256() []byte {
	return d.FileSHA256
}

// GetFileEncSHA256 implements the DownloadableMessage interface
func (d *MediaDownloader) GetFileEncSHA256() []byte {
	return d.FileEncSHA256
}

// GetMediaType implements the DownloadableMessage interface
func (d *MediaDownloader) GetMediaType() whatsmeow.MediaType {
	return d.MediaType
}

func iqReadTimeout() time.Duration {
	return envBoundedDurationSeconds("BOB_WHATSAPP_IQ_TIMEOUT_SECONDS", 15, 2, 120)
}

func mediaDownloadTimeout() time.Duration {
	return envBoundedDurationSeconds("BOB_WHATSAPP_DOWNLOAD_TIMEOUT_SECONDS", 30, 5, 300)
}

// requestIQContext derives a bounded request context so hung WhatsApp IQs
// or cancelled HTTP callers cannot leak goroutines across 24/7 uptime.
func requestIQContext(r *http.Request, timeout time.Duration) (context.Context, context.CancelFunc) {
	parent := context.Background()
	if r != nil && r.Context() != nil {
		parent = r.Context()
	}
	return context.WithTimeout(parent, timeout)
}

// outboundSendContext bounds non-idempotent outbound sends without cancelling
// mid-flight if the local HTTP caller disconnects early.
func outboundSendContext(timeout time.Duration) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), timeout)
}

// Function to download media from a message
func downloadMedia(ctx context.Context, client *whatsmeow.Client, messageStore *MessageStore, messageID, chatJID string) (bool, string, string, string, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	// Query the database for the message
	var mediaType, filename, url string
	var mediaKey, fileSHA256, fileEncSHA256 []byte
	var fileLength uint64
	var err error

	// First, check if we already have this file
	chatHash := sha256.Sum256([]byte(chatJID))
	storeDir := messageStore.storeDir
	if strings.TrimSpace(storeDir) == "" {
		storeDir = "store"
	}
	chatDir := filepath.Join(storeDir, "media", fmt.Sprintf("%x", chatHash[:8]))
	localPath := ""

	// Get media info from the database
	mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength, err = messageStore.GetMediaInfo(messageID, chatJID)

	if err != nil {
		// Try to get basic info if extended info isn't available
		err = messageStore.db.QueryRow(
			"SELECT COALESCE(media_type, ''), COALESCE(filename, '') FROM messages WHERE id = ? AND chat_jid = ?",
			messageID, chatJID,
		).Scan(&mediaType, &filename)

		if err != nil {
			return false, "", "", "", fmt.Errorf("failed to find message: %v", err)
		}
	}

	// Check if this is a media message
	if mediaType == "" {
		return false, "", "", "", fmt.Errorf("not a media message")
	}

	// Create directory for the chat if it doesn't exist
	if err := ensurePrivateDir(chatDir); err != nil {
		return false, "", "", "", fmt.Errorf("failed to create chat directory: %v", err)
	}

	// Generate a local path for the file
	filename = messageScopedMediaFilename(filename, messageID, mediaType)
	localPath = filepath.Join(chatDir, filename)

	// Get absolute path
	absPath, err := filepath.Abs(localPath)
	if err != nil {
		return false, "", "", "", fmt.Errorf("failed to get absolute path: %v", err)
	}

	// Check if file already exists cleanly (non-empty regular file)
	if info, err := os.Stat(localPath); err == nil && info.Mode().IsRegular() && info.Size() > 0 {
		// File exists, return it
		return true, mediaType, filename, absPath, nil
	}

	// Extract direct path from recovered direct_path column or stored URL
	var directPath string
	_ = messageStore.db.QueryRow(
		"SELECT COALESCE(direct_path, '') FROM messages WHERE id = ? AND chat_jid = ?",
		messageID, chatJID,
	).Scan(&directPath)
	directPath = strings.TrimSpace(directPath)
	if directPath == "" {
		directPath = extractDirectPathFromURL(url)
	}

	// If we don't have usable download locator + crypto metadata, we can't download
	if (strings.TrimSpace(url) == "" && directPath == "") || len(mediaKey) == 0 || len(fileSHA256) == 0 || len(fileEncSHA256) == 0 || fileLength == 0 {
		return false, "", "", "", fmt.Errorf("incomplete media information for download")
	}
	if client == nil || !client.IsConnected() || !client.IsLoggedIn() {
		return false, "", "", "", whatsmeow.ErrNotConnected
	}

	fmt.Printf("Attempting governed media download...\n")

	// Create a downloader that implements DownloadableMessage
	var waMediaType whatsmeow.MediaType
	switch mediaType {
	case "image":
		waMediaType = whatsmeow.MediaImage
	case "video":
		waMediaType = whatsmeow.MediaVideo
	case "audio":
		waMediaType = whatsmeow.MediaAudio
	case "document":
		waMediaType = whatsmeow.MediaDocument
	case "sticker":
		waMediaType = whatsmeow.MediaImage
	default:
		return false, "", "", "", fmt.Errorf("unsupported media type: %s", mediaType)
	}

	downloader := &MediaDownloader{
		URL:           url,
		DirectPath:    directPath,
		MediaKey:      mediaKey,
		FileLength:    fileLength,
		FileSHA256:    fileSHA256,
		FileEncSHA256: fileEncSHA256,
		MediaType:     waMediaType,
	}

	// Stream into a private temporary file. whatsmeow verifies the encrypted
	// and plaintext hashes before we atomically publish the final path, so a
	// crash or failed download cannot leave a partial file that looks complete.
	tempFile, err := os.CreateTemp(chatDir, ".media-download-*")
	if err != nil {
		return false, "", "", "", fmt.Errorf("failed to create temporary media file: %v", err)
	}
	tempPath := tempFile.Name()
	defer os.Remove(tempPath)
	if err := ensurePrivateFile(tempFile); err != nil {
		tempFile.Close()
		return false, "", "", "", fmt.Errorf("failed to secure temporary media file: %v", err)
	}
	if err := client.DownloadToFile(ctx, downloader, tempFile); err != nil {
		tempFile.Close()
		return false, "", "", "", fmt.Errorf("failed to download media: %w", err)
	}
	if err := tempFile.Sync(); err != nil {
		tempFile.Close()
		return false, "", "", "", fmt.Errorf("failed to sync media file: %v", err)
	}
	info, err := tempFile.Stat()
	if err != nil {
		tempFile.Close()
		return false, "", "", "", fmt.Errorf("failed to inspect downloaded media: %v", err)
	}
	if err := tempFile.Close(); err != nil {
		return false, "", "", "", fmt.Errorf("failed to close media file: %v", err)
	}
	if err := os.Rename(tempPath, localPath); err != nil {
		return false, "", "", "", fmt.Errorf("failed to publish media file: %v", err)
	}

	fmt.Printf("Successfully downloaded governed media (%d bytes)\n", info.Size())
	return true, mediaType, filename, absPath, nil
}

func isWindowsReservedDeviceName(stem string) bool {
	switch strings.ToUpper(strings.TrimRight(stem, ". ")) {
	case "CON", "PRN", "AUX", "NUL",
		"COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
		"LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9":
		return true
	default:
		return false
	}
}

func boundedMediaExtension(ext string) string {
	if len(ext) <= 24 {
		return ext
	}
	return ext[:24]
}

func truncateUTF8Filename(name string, maxBytes int) string {
	if len(name) <= maxBytes {
		return name
	}
	ext := boundedMediaExtension(filepath.Ext(name))
	stem := strings.TrimSuffix(name, filepath.Ext(name))
	budget := maxBytes - len(ext)
	if budget < 1 {
		budget = maxBytes
		ext = ""
	}
	var out strings.Builder
	for _, r := range stem {
		runeLen := utf8.RuneLen(r)
		if runeLen <= 0 {
			runeLen = 1
		}
		if out.Len()+runeLen > budget {
			break
		}
		out.WriteRune(r)
	}
	trimmed := strings.TrimRight(out.String(), ". ")
	if trimmed == "" {
		return ""
	}
	return trimmed + ext
}

func sanitizeNTFSFilenameComponent(raw string) string {
	cleaned := strings.ReplaceAll(strings.TrimSpace(raw), "\\", "/")
	if idx := strings.LastIndexByte(cleaned, '/'); idx >= 0 {
		cleaned = cleaned[idx+1:]
	}
	var out strings.Builder
	for _, r := range cleaned {
		if r == 0x7f {
			continue
		}
		if r < 0x20 || strings.ContainsRune(`<>:"/\|?*`, r) {
			if r < 0x20 {
				continue
			}
			out.WriteByte('_')
		} else {
			out.WriteRune(r)
		}
	}
	return strings.TrimRight(strings.TrimSpace(out.String()), ". ")
}

func safeMediaFilename(filename, messageID, mediaType string) string {
	name := truncateUTF8Filename(sanitizeNTFSFilenameComponent(filename), 180)
	if name == "" || name == "." || name == ".." {
		extension := map[string]string{"image": ".jpg", "video": ".mp4", "audio": ".ogg"}[mediaType]
		sum := sha256.Sum256([]byte(messageID))
		return fmt.Sprintf("media-%x%s", sum[:8], extension)
	}
	stem := name
	if dotIdx := strings.IndexByte(name, '.'); dotIdx >= 0 {
		stem = name[:dotIdx]
	}
	if isWindowsReservedDeviceName(stem) {
		name = "_" + name
	}
	return name
}

func messageScopedMediaFilename(filename, messageID, mediaType string) string {
	name := safeMediaFilename(filename, messageID, mediaType)
	extension := boundedMediaExtension(filepath.Ext(name))
	sum := sha256.Sum256([]byte(messageID))
	return fmt.Sprintf("media-%x%s", sum[:8], extension)
}

// Extract direct path from a WhatsApp media URL
func extractDirectPathFromURL(url string) string {
	// whatsmeow's DownloadMediaWithPath appends additional parameters with
	// '&', so the original signed query string must remain attached. Dropping
	// it changes `/file.enc?ccb=...` into `/file.enc&hash=...`, which WhatsApp's
	// media CDN rejects with HTTP 403.
	parsed, err := urlpkg.Parse(strings.TrimSpace(url))
	if err != nil || parsed.Scheme == "" || parsed.Host == "" || parsed.Path == "" {
		return ""
	}
	directPath := parsed.EscapedPath()
	if parsed.RawQuery != "" {
		directPath += "?" + parsed.RawQuery
	}
	return directPath
}

func startRESTServer(client *whatsmeow.Client, messageStore *MessageStore, port int) (*http.Server, <-chan error, error) {
	return startRESTServerWithToken(client, messageStore, port, loadBridgeToken(""))
}

func startRESTServerWithToken(client *whatsmeow.Client, messageStore *MessageStore, port int, bridgeToken string) (*http.Server, <-chan error, error) {
	return startRESTServerWithUDS(client, messageStore, port, bridgeToken, "")
}

func startRESTServerWithUDS(client *whatsmeow.Client, messageStore *MessageStore, port int, bridgeToken, udsPath string) (*http.Server, <-chan error, error) {
	listener, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil {
		return nil, nil, err
	}
	udsListener, err := listenUDS(udsPath)
	if err != nil {
		_ = listener.Close()
		return nil, nil, err
	}
	mux := http.NewServeMux()
	// Read-only health endpoint for local supervisors and MCP diagnostics.
	mux.HandleFunc("/api/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		paired := client != nil && client.Store != nil && client.Store.ID != nil
		connected := client != nil && client.IsConnected()
		loggedIn := client != nil && client.IsLoggedIn()
		storeID := ""
		loggedOut := !paired
		var opsSummary interface{} = map[string]interface{}{}
		var protoHealth interface{} = map[string]interface{}{}
		if messageStore != nil {
			storeID = bridgeStoreFingerprint(messageStore.storeDir)
			loggedOut = !paired || isLatestBridgeEventLoggedOut(messageStore.db)
			opsSummary = messageStore.operationalSummary()
			protoHealth = whatsmeowProtocolHealth(messageStore)
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]interface{}{
			"success":        true,
			"bridge":         "bob-whatsapp-mcp",
			"bridge_version": bridgeVersion,
			"store_id":       storeID,
			"paired":         paired,
			"connected":      connected,
			"logged_in":      loggedIn,
			"logged_out":     loggedOut,
			"uds_enabled":    udsListener != nil,
			"operations":     opsSummary,
			"protocol":       protoHealth,
		})
	})

	// Token-authenticated identity check for multi-profile/side-by-side bridge isolation.
	mux.HandleFunc("/api/bridge-identity", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		storeID := ""
		if messageStore != nil {
			storeID = bridgeStoreFingerprint(messageStore.storeDir)
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"success":        true,
			"bridge":         "bob-whatsapp-mcp",
			"bridge_version": bridgeVersion,
			"store_id":       storeID,
			"uds_enabled":    udsListener != nil,
		})
	})

	// Handler for sending messages
	mux.HandleFunc("/api/send", func(w http.ResponseWriter, r *http.Request) {
		// Only allow POST requests
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}

		// Parse the request body
		var req SendMessageRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}

		// Validate request
		if req.Recipient == "" {
			http.Error(w, "Recipient is required", http.StatusBadRequest)
			return
		}

		if req.Message == "" && req.MediaPath == "" {
			http.Error(w, "Message or media path is required", http.StatusBadRequest)
			return
		}
		if req.IdempotencyKey == "" {
			http.Error(w, "Idempotency key is required", http.StatusBadRequest)
			return
		}
		operationKind := "send_message"
		var mediaData []byte
		mediaDigest := ""
		if req.MediaPath != "" {
			operationKind = "send_media"
			var err error
			mediaData, mediaDigest, err = readMutationFile(req.MediaPath, 0)
			if err != nil {
				http.Error(w, err.Error(), http.StatusBadRequest)
				return
			}
		}
		operation := bridgeOperationFingerprint(operationKind, req.Recipient, req.Message, req.MediaPath, mediaDigest)
		messageID := client.GenerateMessageID()
		if messageID == "" {
			http.Error(w, "failed to allocate WhatsApp message identity", http.StatusServiceUnavailable)
			return
		}
		status, priorMessage, reserved, err := messageStore.reserveBridgeOperationWithMessageID(req.IdempotencyKey, operation, string(messageID))
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			w.Header().Set("Content-Type", "application/json")
			switch status {
			case "sent":
				json.NewEncoder(w).Encode(SendMessageResponse{
					Success: true, Message: priorMessage, DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey,
					MessageID: messageStore.bridgeOperationMessageID(req.IdempotencyKey),
				})
			case "failed":
				w.WriteHeader(http.StatusUnprocessableEntity)
				json.NewEncoder(w).Encode(SendMessageResponse{
					Success: false, Message: priorMessage, DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey,
				})
			default:
				w.WriteHeader(http.StatusConflict)
				json.NewEncoder(w).Encode(SendMessageResponse{
					Success: false, Message: "Prior delivery outcome is ambiguous; automatic retry blocked",
					DeliveryStatus: "ambiguous", IdempotencyKey: req.IdempotencyKey,
				})
			}
			return
		}

		fmt.Println("Received idempotent send request", req.IdempotencyKey)

		// Send and atomically expose the accepted payload to future agent reads.
		outcome, sendErr := sendWhatsAppMessage(client, req.Recipient, req.Message, req.MediaPath, mediaData, messageID)
		if sendErr != nil {
			message := sendErr.Error()
			deliveryStatus := "failed"
			var ambiguousErr *ambiguousOutboundSendError
			if errors.As(sendErr, &ambiguousErr) {
				message = "Delivery outcome is ambiguous; automatic retry blocked"
				deliveryStatus = "ambiguous"
			} else if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", message, ""); err != nil {
				message = "Delivery outcome is ambiguous; automatic retry blocked"
				deliveryStatus = "ambiguous"
			}
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{
				Success: false, Message: message, DeliveryStatus: deliveryStatus, IdempotencyKey: req.IdempotencyKey,
				MessageID: messageStore.bridgeOperationMessageID(req.IdempotencyKey),
			})
			return
		}
		resultMessage := fmt.Sprintf("Message sent to %s", req.Recipient)
		sender := ""
		if client.Store.ID != nil {
			sender = client.Store.ID.User
		}
		if err := messageStore.finishSentBridgeMessage(
			req.IdempotencyKey, resultMessage, outcome.MessageID, outcome.Recipient.String(), sender,
			outcome.Message, outcome.Timestamp,
		); err != nil {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{
				Success: false, Message: "Delivery outcome is ambiguous; automatic retry blocked",
				DeliveryStatus: "ambiguous", IdempotencyKey: req.IdempotencyKey, MessageID: outcome.MessageID,
			})
			return
		}
		// Set response headers
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(SendMessageResponse{
			Success: true, Message: resultMessage, DeliveryStatus: "sent",
			IdempotencyKey: req.IdempotencyKey, MessageID: outcome.MessageID,
		})
	})

	// Handler for downloading media
	mux.HandleFunc("/api/download", func(w http.ResponseWriter, r *http.Request) {
		// Only allow POST requests
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}

		// Parse the request body
		var req DownloadMediaRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}

		// Validate request
		if req.MessageID == "" || req.ChatJID == "" {
			http.Error(w, "Message ID and Chat JID are required", http.StatusBadRequest)
			return
		}

		// Download the media under a bounded request-linked context.
		dlCtx, cancel := requestIQContext(r, mediaDownloadTimeout())
		defer cancel()
		success, mediaType, filename, path, err := downloadMedia(dlCtx, client, messageStore, req.MessageID, req.ChatJID)

		// Set response headers
		w.Header().Set("Content-Type", "application/json")

		// Handle download result
		if !success || err != nil {
			errorCode, publicMessage, retryable := classifyMediaDownloadError(err)
			fmt.Printf("Governed media download failed (code=%s)\n", errorCode)
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(DownloadMediaResponse{
				Success: false, Message: publicMessage,
				ErrorCode: errorCode, Retryable: retryable,
			})
			return
		}

		// Send successful response
		json.NewEncoder(w).Encode(DownloadMediaResponse{
			Success:  true,
			Message:  fmt.Sprintf("Successfully downloaded %s media", mediaType),
			Filename: filename,
			Path:     path,
		})
	})

	// Handler for setting presence / typing indicators
	mux.HandleFunc("/api/presence", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req PresenceRequest
		var err error
		if decodeErr := json.NewDecoder(r.Body).Decode(&req); decodeErr != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if strings.TrimSpace(req.Recipient) == "" {
			http.Error(w, "Recipient is required", http.StatusBadRequest)
			return
		}
		targetJID, err := parseOutboundRecipientJID(req.Recipient)
		if err != nil {
			http.Error(w, fmt.Sprintf("Invalid JID: %v", err), http.StatusBadRequest)
			return
		}

		iqCtx, iqCancel := requestIQContext(r, iqReadTimeout())
		defer iqCancel()

		var chatPresence types.ChatPresence
		var isChatPresence bool
		switch strings.ToLower(req.Presence) {
		case "composing", "typing":
			chatPresence = types.ChatPresenceComposing
			isChatPresence = true
		case "paused":
			chatPresence = types.ChatPresencePaused
			isChatPresence = true
		case "available", "online":
			err = client.SendPresence(iqCtx, types.PresenceAvailable)
		case "unavailable", "offline":
			err = client.SendPresence(iqCtx, types.PresenceUnavailable)
		default:
			http.Error(w, "Unsupported presence value", http.StatusBadRequest)
			return
		}

		if isChatPresence {
			err = client.SendChatPresence(iqCtx, targetJID, chatPresence, types.ChatPresenceMediaText)
		}

		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: err.Error()})
		} else {
			json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: "Presence updated"})
		}
	})

	// Handler for mark read
	mux.HandleFunc("/api/read", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req ReadReceiptRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if strings.TrimSpace(req.ChatJID) == "" || len(req.MessageIDs) == 0 {
			http.Error(w, "Chat JID and at least one message ID are required", http.StatusBadRequest)
			return
		}
		chatJID, err := types.ParseJID(req.ChatJID)
		if err != nil {
			http.Error(w, "Invalid chat JID", http.StatusBadRequest)
			return
		}
		readCtx, readCancel := requestIQContext(r, iqReadTimeout())
		err = client.MarkRead(readCtx, req.MessageIDs, time.Now(), chatJID, types.EmptyJID)
		readCancel()
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: err.Error()})
		} else {
			json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: "Marked as read"})
		}
	})

	// Handler for emoji reactions
	mux.HandleFunc("/api/react", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req ReactionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateReactionRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		recipientJID, err := parseOutboundRecipientJID(req.Recipient)
		if err != nil || recipientJID.IsEmpty() || recipientJID.User == "" || recipientJID.Server == "" {
			http.Error(w, "Invalid recipient JID", http.StatusBadRequest)
			return
		}
		storedSender, _, fromMe, deleted, lookupErr := messageStore.messageIdentity(req.MessageID, recipientJID.String())
		if lookupErr != nil || deleted {
			http.Error(w, "reaction target is unavailable in the governed store", http.StatusUnprocessableEntity)
			return
		}
		targetSenderJID, err := resolveReactionTargetSender(storedSender, fromMe, recipientJID, client.Store.ID)
		if err != nil || targetSenderJID.IsEmpty() || targetSenderJID.User == "" {
			http.Error(w, "reaction target sender is unavailable", http.StatusUnprocessableEntity)
			return
		}
		operation := bridgeOperationFingerprint("react_message", recipientJID.String(), req.MessageID, targetSenderJID.String(), req.Emoji)
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, messageStore.bridgeOperationMessageID(req.IdempotencyKey))
			return
		}
		msg := client.BuildReaction(recipientJID, targetSenderJID, req.MessageID, req.Emoji)
		reactCtx, reactCancel := outboundSendContext(90 * time.Second)
		response, err := client.SendMessage(reactCtx, recipientJID, msg)
		reactCancel()
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", err.Error(), "")
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: err.Error(), DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey})
		} else {
			actorJID := ""
			if client.Store.ID != nil {
				actorJID = client.Store.ID.String()
			}
			sourceMessageID := string(response.ID)
			if err := messageStore.finishReactionBridgeMessage(req.IdempotencyKey, req.MessageID, recipientJID.String(), actorJID, req.Emoji, sourceMessageID, response.Timestamp); err != nil {
				writeOperationReplay(w, "pending", "", req.IdempotencyKey, sourceMessageID)
				return
			}
			message := "Reaction removed"
			if req.Emoji != "" {
				message = fmt.Sprintf("Reacted with %s", req.Emoji)
			}
			json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: message, DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey, MessageID: sourceMessageID})
		}
	})

	// Handler for revoking message
	mux.HandleFunc("/api/revoke", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req RevokeRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateRevokeRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		chatJID, err := types.ParseJID(req.ChatJID)
		if err != nil || chatJID.IsEmpty() || chatJID.User == "" || chatJID.Server == "" {
			http.Error(w, "Invalid chat JID", http.StatusBadRequest)
			return
		}
		_, _, fromMe, deleted, lookupErr := messageStore.messageIdentity(req.MessageID, chatJID.String())
		if lookupErr != nil || deleted || !fromMe {
			http.Error(w, "only an available locally observed sent message can be revoked", http.StatusUnprocessableEntity)
			return
		}
		operation := bridgeOperationFingerprint("revoke_message", chatJID.String(), req.MessageID)
		status, priorMessage, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			w.Header().Set("Content-Type", "application/json")
			switch status {
			case "sent":
				json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: priorMessage, DeliveryStatus: "revoked", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
			case "failed":
				w.WriteHeader(http.StatusUnprocessableEntity)
				json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: priorMessage, DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
			default:
				w.WriteHeader(http.StatusConflict)
				json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: "Prior revocation outcome is ambiguous; automatic retry blocked", DeliveryStatus: "ambiguous", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
			}
			return
		}
		revokeCtx, revokeCancel := requestIQContext(r, iqReadTimeout())
		response, err := client.RevokeMessage(revokeCtx, chatJID, req.MessageID)
		revokeCancel()
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", err.Error(), req.MessageID)
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: err.Error(), DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
		} else {
			actorJID := ""
			if client.Store.ID != nil {
				actorJID = client.Store.ID.String()
			}
			if err := messageStore.finishRevokedBridgeMessage(req.IdempotencyKey, req.MessageID, chatJID.String(), actorJID, string(response.ID), response.Timestamp); err != nil {
				w.WriteHeader(http.StatusInternalServerError)
				json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: "Revocation outcome is ambiguous; automatic retry blocked", DeliveryStatus: "ambiguous", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
				return
			}
			json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: "Message revoked", DeliveryStatus: "revoked", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
		}
	})

	// Handler for sending an exact reply to a specific message.
	mux.HandleFunc("/api/message/reply", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req ReplyMessageRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		chatJID, err := validateMutationIdentity(req.ChatJID, req.IdempotencyKey)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		message, err := buildReplyMessage(req)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		storedSender, storedContent, _, deleted, err := messageStore.messageIdentity(req.QuotedMessageID, req.ChatJID)
		if err != nil || deleted {
			http.Error(w, "quoted message is unavailable in the governed store", http.StatusUnprocessableEntity)
			return
		}
		quotedSender, _ := types.ParseJID(req.QuotedSenderJID)
		if !storedSenderMatchesJID(storedSender, quotedSender) || req.QuotedText != "" && req.QuotedText != storedContent {
			http.Error(w, "quoted message identity does not match the governed store", http.StatusConflict)
			return
		}
		message.GetExtendedTextMessage().GetContextInfo().QuotedMessage = &waProto.Message{Conversation: proto.String(storedContent)}
		operation := bridgeOperationFingerprint("reply_message", req.ChatJID, req.Message, req.QuotedMessageID, req.QuotedSenderJID, storedContent)
		reservedMessageID := client.GenerateMessageID()
		if reservedMessageID == "" {
			http.Error(w, "failed to allocate WhatsApp message identity", http.StatusServiceUnavailable)
			return
		}
		status, prior, reserved, err := messageStore.reserveBridgeOperationWithMessageID(req.IdempotencyKey, operation, string(reservedMessageID))
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, messageStore.bridgeOperationMessageID(req.IdempotencyKey))
			return
		}
		sendCtx, sendCancel := outboundSendContext(90 * time.Second)
		response, sendErr := client.SendMessage(sendCtx, chatJID, message, whatsmeow.SendRequestExtra{ID: reservedMessageID})
		sendCancel()
		w.Header().Set("Content-Type", "application/json")
		if sendErr != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: "Delivery outcome is ambiguous; automatic retry blocked", DeliveryStatus: "ambiguous", IdempotencyKey: req.IdempotencyKey, MessageID: string(reservedMessageID)})
			return
		}
		messageID := string(response.ID)
		sender := ""
		if client.Store.ID != nil {
			sender = client.Store.ID.User
		}
		if err := messageStore.finishSentBridgeMessage(req.IdempotencyKey, "Reply sent", messageID, chatJID.String(), sender, message, response.Timestamp); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, messageID)
			return
		}
		json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: "Reply sent", DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey, MessageID: messageID})
	})

	// Handler for editing a previously sent message.
	mux.HandleFunc("/api/message/edit", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req EditMessageRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		chatJID, err := validateMutationIdentity(req.ChatJID, req.IdempotencyKey)
		if err != nil || strings.TrimSpace(req.MessageID) == "" || strings.TrimSpace(req.Message) == "" {
			http.Error(w, "chat JID, message ID, message, and idempotency key are required", http.StatusBadRequest)
			return
		}
		_, _, fromMe, deleted, lookupErr := messageStore.messageIdentity(req.MessageID, req.ChatJID)
		if lookupErr != nil || deleted || !fromMe {
			http.Error(w, "only an available locally observed sent message can be edited", http.StatusUnprocessableEntity)
			return
		}
		operation := bridgeOperationFingerprint("edit_message", req.ChatJID, req.MessageID, req.Message)
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, req.MessageID)
			return
		}
		editCtx, editCancel := outboundSendContext(90 * time.Second)
		response, sendErr := client.SendMessage(editCtx, chatJID, client.BuildEdit(chatJID, req.MessageID, &waProto.Message{Conversation: proto.String(req.Message)}))
		editCancel()
		w.Header().Set("Content-Type", "application/json")
		if sendErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", sendErr.Error(), req.MessageID)
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: sendErr.Error(), DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
			return
		}
		actor := ""
		if client.Store.ID != nil {
			actor = client.Store.ID.String()
		}
		if err := messageStore.finishEditedBridgeMessage(req.IdempotencyKey, req.MessageID, chatJID.String(), actor, req.Message, string(response.ID), response.Timestamp); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, req.MessageID)
			return
		}
		json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: "Message edited", DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
	})

	// Handler for starring or unstarring one message through synchronized app state.
	mux.HandleFunc("/api/message/star", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req StarMessageRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		chatJID, err := validateMutationIdentity(req.ChatJID, req.IdempotencyKey)
		if err != nil || strings.TrimSpace(req.MessageID) == "" {
			http.Error(w, "chat JID, message ID, and idempotency key are required", http.StatusBadRequest)
			return
		}
		senderJID, err := types.ParseJID(req.SenderJID)
		if err != nil || senderJID.IsEmpty() || senderJID.User == "" || senderJID.Server == "" {
			http.Error(w, "valid sender JID is required", http.StatusBadRequest)
			return
		}
		storedSender, _, storedFromMe, deleted, lookupErr := messageStore.messageIdentity(req.MessageID, req.ChatJID)
		if lookupErr != nil || deleted {
			http.Error(w, "message is unavailable in the governed store", http.StatusUnprocessableEntity)
			return
		}
		if !storedSenderMatchesJID(storedSender, senderJID) || req.FromMe != storedFromMe {
			http.Error(w, "message sender identity does not match the governed store", http.StatusConflict)
			return
		}
		operation := bridgeOperationFingerprint("star_message", req.ChatJID, req.MessageID, req.SenderJID, fmt.Sprint(req.FromMe), fmt.Sprint(req.Starred))
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, req.MessageID)
			return
		}
		action := "Message unstarred"
		if req.Starred {
			action = "Message starred"
		}
		starCtx, starCancel := requestIQContext(r, iqReadTimeout())
		sendErr := client.SendAppState(starCtx, appstate.BuildStar(chatJID, senderJID, req.MessageID, req.FromMe, req.Starred))
		starCancel()
		w.Header().Set("Content-Type", "application/json")
		if sendErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", sendErr.Error(), req.MessageID)
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: sendErr.Error(), DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
			return
		}
		if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", action, req.MessageID); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, req.MessageID)
			return
		}
		json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: action, DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey, MessageID: req.MessageID})
	})

	// Handlers for synchronized archive, pin, and mute state.
	for path, operation := range map[string]string{"/api/chat/archive": "archive_chat", "/api/chat/pin": "pin_chat", "/api/chat/mute": "mute_chat"} {
		path, operation := path, operation
		mux.HandleFunc(path, func(w http.ResponseWriter, r *http.Request) {
			if r.Method != http.MethodPost {
				http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
				return
			}
			var req ChatStateRequest
			if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
				http.Error(w, "Invalid request format", http.StatusBadRequest)
				return
			}
			chatJID, err := validateMutationIdentity(req.ChatJID, req.IdempotencyKey)
			if err != nil || req.DurationSeconds < 0 || req.DurationSeconds > int64((365*24*time.Hour)/time.Second) {
				http.Error(w, "invalid chat state request", http.StatusBadRequest)
				return
			}
			fingerprint := bridgeOperationFingerprint(operation, req.ChatJID, fmt.Sprint(req.State), fmt.Sprint(req.DurationSeconds))
			status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, fingerprint)
			if err != nil {
				http.Error(w, err.Error(), http.StatusConflict)
				return
			}
			if !reserved {
				writeOperationReplay(w, status, prior, req.IdempotencyKey, "")
				return
			}
			var patch appstate.PatchInfo
			switch operation {
			case "archive_chat":
				patch = appstate.BuildArchive(chatJID, req.State, time.Time{}, nil)
			case "pin_chat":
				patch = appstate.BuildPin(chatJID, req.State)
			default:
				patch = appstate.BuildMute(chatJID, req.State, time.Duration(req.DurationSeconds)*time.Second)
			}
			stateCtx, stateCancel := requestIQContext(r, iqReadTimeout())
			sendErr := client.SendAppState(stateCtx, patch)
			stateCancel()
			action := strings.ReplaceAll(operation, "_", " ") + " updated"
			w.Header().Set("Content-Type", "application/json")
			if sendErr != nil {
				_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", sendErr.Error(), "")
				w.WriteHeader(http.StatusInternalServerError)
				json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: sendErr.Error(), DeliveryStatus: "failed", IdempotencyKey: req.IdempotencyKey})
				return
			}
			if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", action, ""); err != nil {
				writeOperationReplay(w, "pending", "", req.IdempotencyKey, "")
				return
			}
			json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: action, DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey})
		})
	}

	// Read-only group discovery and invitation inspection.
	mux.HandleFunc("/api/groups", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		groups, err := client.GetJoinedGroups(ctx)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "count": len(groups), "groups": groups})
	})

	mux.HandleFunc("/api/group/invite", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		if code := strings.TrimSpace(r.URL.Query().Get("code")); code != "" {
			info, err := client.GetGroupInfoFromLink(ctx, code)
			w.Header().Set("Content-Type", "application/json")
			if err != nil {
				w.WriteHeader(http.StatusUnprocessableEntity)
				json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
				return
			}
			json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "group_info": info})
			return
		}
		groupJID, err := parseGroupJID(r.URL.Query().Get("group_jid"), "group")
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		link, err := client.GetGroupInviteLink(ctx, groupJID, false)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "invite_link": link})
	})

	mux.HandleFunc("/api/group/join-requests", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		groupJID, err := parseGroupJID(r.URL.Query().Get("group_jid"), "group")
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		requests, err := client.GetGroupRequestParticipants(ctx, groupJID)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "count": len(requests), "requests": requests})
	})

	mux.HandleFunc("/api/group/community", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		communityJID, err := parseGroupJID(r.URL.Query().Get("community_jid"), "community")
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		groups, err := client.GetSubGroups(ctx, communityJID)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "count": len(groups), "groups": groups})
	})

	// One exact, payload-bound execution surface for all group mutations.
	mux.HandleFunc("/api/group/action", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req GroupActionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateGroupActionRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		var groupPhoto []byte
		groupPhotoDigest := ""
		if req.Action == "set_photo" && req.PhotoPath != "" {
			var fileErr error
			groupPhoto, groupPhotoDigest, fileErr = readMutationFile(req.PhotoPath, 5*1024*1024)
			if fileErr != nil {
				http.Error(w, fileErr.Error(), http.StatusBadRequest)
				return
			}
			if len(groupPhoto) < 3 || groupPhoto[0] != 0xff || groupPhoto[1] != 0xd8 || groupPhoto[2] != 0xff {
				http.Error(w, "group photo must be JPEG", http.StatusBadRequest)
				return
			}
		}
		payload, _ := json.Marshal(req)
		operation := bridgeOperationFingerprint("group_"+req.Action, string(payload), groupPhotoDigest)
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, messageStore.bridgeOperationMessageID(req.IdempotencyKey))
			return
		}

		ctx, ctxCancel := requestIQContext(r, iqReadTimeout())
		defer ctxCancel()
		var result interface{}
		var operationErr error
		resultMessage := "Group action completed"
		var groupJID types.JID
		if req.GroupJID != "" {
			groupJID, _ = parseGroupJID(req.GroupJID, "group")
		}
		switch req.Action {
		case "create":
			participants, _ := parseParticipantJIDs(req.Participants)
			var parentJID types.JID
			if req.ParentJID != "" {
				parentJID, operationErr = parseGroupJID(req.ParentJID, "parent")
			}
			if operationErr == nil {
				result, operationErr = client.CreateGroup(ctx, whatsmeow.ReqCreateGroup{
					Name: req.Name, Participants: participants,
					GroupParent:       types.GroupParent{IsParent: req.IsCommunity},
					GroupLinkedParent: types.GroupLinkedParent{LinkedParentJID: parentJID},
				})
			}
			resultMessage = "Group created"
		case "leave":
			operationErr = client.LeaveGroup(ctx, groupJID)
			resultMessage = "Group left"
		case "participants":
			participants, _ := parseParticipantJIDs(req.Participants)
			result, operationErr = client.UpdateGroupParticipants(ctx, groupJID, participants, whatsmeow.ParticipantChange(req.ParticipantAction))
			resultMessage = "Group participants updated"
		case "set_name":
			operationErr = client.SetGroupName(ctx, groupJID, req.Name)
			resultMessage = "Group name updated"
		case "set_description":
			operationErr = client.SetGroupDescription(ctx, groupJID, req.Description)
			resultMessage = "Group description updated"
		case "set_photo":
			result, operationErr = client.SetGroupPhoto(ctx, groupJID, groupPhoto)
			resultMessage = "Group photo updated"
		case "set_announce":
			operationErr = client.SetGroupAnnounce(ctx, groupJID, req.Enabled)
			resultMessage = "Group announcement policy updated"
		case "set_locked":
			operationErr = client.SetGroupLocked(ctx, groupJID, req.Enabled)
			resultMessage = "Group metadata policy updated"
		case "set_join_approval":
			operationErr = client.SetGroupJoinApprovalMode(ctx, groupJID, req.Enabled)
			resultMessage = "Group join approval updated"
		case "set_member_add":
			operationErr = client.SetGroupMemberAddMode(ctx, groupJID, types.GroupMemberAddMode(req.MemberAddMode))
			resultMessage = "Group member-add policy updated"
		case "reset_invite":
			result, operationErr = client.GetGroupInviteLink(ctx, groupJID, true)
			resultMessage = "Group invite link reset"
		case "join_invite":
			result, operationErr = client.JoinGroupWithLink(ctx, req.InviteCode)
			resultMessage = "Group joined"
		case "decide_join_requests":
			participants, _ := parseParticipantJIDs(req.Participants)
			result, operationErr = client.UpdateGroupRequestParticipants(ctx, groupJID, participants, whatsmeow.ParticipantRequestChange(req.Decision))
			resultMessage = "Group join requests decided"
		case "link_community", "unlink_community":
			childJID, _ := parseGroupJID(req.ChildGroupJID, "child")
			if req.Action == "link_community" {
				operationErr = client.LinkGroup(ctx, groupJID, childJID)
				resultMessage = "Community group linked"
			} else {
				operationErr = client.UnlinkGroup(ctx, groupJID, childJID)
				resultMessage = "Community group unlinked"
			}
		}
		w.Header().Set("Content-Type", "application/json")
		if operationErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", operationErr.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": operationErr.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", resultMessage, ""); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, "")
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "message": resultMessage, "delivery_status": "sent", "idempotency_key": req.IdempotencyKey, "result": result})
	})

	// Bounded identity and account reads. Signed profile-picture transport URLs are never returned.
	mux.HandleFunc("/api/account", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		action := r.URL.Query().Get("action")
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		var result interface{}
		var err error
		switch action {
		case "registration":
			values := r.URL.Query()["phone"]
			if len(values) == 0 || len(values) > 100 {
				http.Error(w, "phone must contain between 1 and 100 values", http.StatusBadRequest)
				return
			}
			phones := make([]string, 0, len(values))
			for _, value := range values {
				normalized, normalizeErr := normalizeRegistrationPhone(value)
				if normalizeErr != nil {
					http.Error(w, normalizeErr.Error(), http.StatusBadRequest)
					return
				}
				phones = append(phones, normalized)
			}
			var registrations []types.IsOnWhatsAppResponse
			registrations, err = client.IsOnWhatsApp(ctx, phones)
			rows := make([]map[string]interface{}, 0, len(registrations))
			for _, item := range registrations {
				rows = append(rows, map[string]interface{}{"query": item.Query, "registered": item.IsIn, "jid": item.JID.String(), "phone_jid": item.PhoneNumber.String(), "verified_name": publicVerifiedName(item.VerifiedName)})
			}
			result = map[string]interface{}{"count": len(rows), "registrations": rows}
		case "user_info":
			values := r.URL.Query()["jid"]
			if len(values) == 0 || len(values) > 100 {
				http.Error(w, "jid must contain between 1 and 100 values", http.StatusBadRequest)
				return
			}
			jids := make([]types.JID, 0, len(values))
			for _, value := range values {
				jid, parseErr := parseUserJID(value, "profile target")
				if parseErr != nil {
					http.Error(w, parseErr.Error(), http.StatusBadRequest)
					return
				}
				jids = append(jids, jid)
			}
			var info map[types.JID]types.UserInfo
			info, err = client.GetUserInfo(ctx, jids)
			rows := make([]map[string]interface{}, 0, len(info))
			for jid, item := range info {
				rows = append(rows, map[string]interface{}{"jid": jid.String(), "status": item.Status, "picture_id": item.PictureID, "lid": item.LID.String(), "verified_name": publicVerifiedName(item.VerifiedName)})
			}
			result = map[string]interface{}{"count": len(rows), "users": rows}
		case "business_profile":
			jid, parseErr := parseUserJID(r.URL.Query().Get("jid"), "business profile target")
			if parseErr != nil {
				http.Error(w, parseErr.Error(), http.StatusBadRequest)
				return
			}
			result, err = client.GetBusinessProfile(ctx, jid)
		case "resolve_contact_qr":
			code := strings.TrimSpace(r.URL.Query().Get("code"))
			if code == "" || len(code) > 2048 {
				http.Error(w, "bounded contact QR code is required", http.StatusBadRequest)
				return
			}
			result, err = client.ResolveContactQRLink(ctx, code)
		case "resolve_business_link":
			code := strings.TrimSpace(r.URL.Query().Get("code"))
			if code == "" || len(code) > 2048 {
				http.Error(w, "bounded business link is required", http.StatusBadRequest)
				return
			}
			result, err = client.ResolveBusinessMessageLink(ctx, code)
		case "own_contact_qr":
			result, err = client.GetContactQRLink(ctx, false)
		case "privacy":
			var settings *types.PrivacySettings
			settings, err = client.TryFetchPrivacySettings(ctx, true)
			if settings != nil {
				result = map[string]string{"group_add": string(settings.GroupAdd), "last_seen": string(settings.LastSeen), "status": string(settings.Status), "profile": string(settings.Profile), "read_receipts": string(settings.ReadReceipts), "online": string(settings.Online), "call_add": string(settings.CallAdd), "messages": string(settings.Messages), "defense": string(settings.Defense), "stickers": string(settings.Stickers)}
			}
		case "blocklist":
			var blocklist *types.Blocklist
			blocklist, err = client.GetBlocklist(ctx, "")
			if blocklist != nil {
				jids := make([]string, 0, len(blocklist.Items))
				for _, item := range blocklist.Items {
					if !item.PN.IsEmpty() {
						jids = append(jids, item.PN.String())
					} else {
						jids = append(jids, item.LID.String())
					}
				}
				result = map[string]interface{}{"count": len(jids), "jids": jids}
			}
		default:
			http.Error(w, "unsupported account read action", http.StatusBadRequest)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "result": result})
	})

	// Exact, payload-bound account mutations.
	mux.HandleFunc("/api/account/action", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req AccountActionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateAccountActionRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		payload, _ := json.Marshal(req)
		operation := bridgeOperationFingerprint("account_"+req.Action, string(payload))
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, "")
			return
		}
		ctx, ctxCancel := requestIQContext(r, iqReadTimeout())
		defer ctxCancel()
		var result interface{}
		resultMessage := "Account setting updated"
		var operationErr error
		switch req.Action {
		case "set_about":
			operationErr = client.SetStatusMessage(ctx, types.SetStatusInput{Text: proto.String(req.Text)})
			resultMessage = "About text updated"
		case "set_display_name":
			operationErr = client.SendAppState(ctx, appstate.BuildSettingPushName(req.Text))
			resultMessage = "Display name updated"
		case "reset_contact_qr":
			result, operationErr = client.GetContactQRLink(ctx, true)
			resultMessage = "Contact QR link reset"
		case "set_privacy":
			result, operationErr = client.SetPrivacySetting(ctx, types.PrivacySettingType(req.PrivacyType), types.PrivacySetting(req.PrivacyValue))
			resultMessage = "Privacy setting updated"
		case "set_disappearing_timer":
			operationErr = client.SetDefaultDisappearingTimer(ctx, time.Duration(req.DurationSeconds)*time.Second)
			resultMessage = "Default disappearing timer updated"
		case "update_blocklist":
			jid, _ := parseUserJID(req.UserJID, "blocklist target")
			result, operationErr = client.UpdateBlocklist(ctx, jid, events.BlocklistChangeAction(req.BlockAction), "")
			resultMessage = "Blocklist updated"
		}
		w.Header().Set("Content-Type", "application/json")
		if operationErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", operationErr.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": operationErr.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", resultMessage, ""); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, "")
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "message": resultMessage, "delivery_status": "sent", "idempotency_key": req.IdempotencyKey, "result": result})
	})

	// Rich message creation with exact payload identity and governed source reconciliation.
	mux.HandleFunc("/api/rich/action", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req RichMessageRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateRichMessageRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		var stickerData []byte
		stickerDigest := ""
		if req.Action == "sticker" {
			var fileErr error
			stickerData, stickerDigest, fileErr = readMutationFile(req.StickerPath, 1024*1024)
			if fileErr != nil {
				http.Error(w, fileErr.Error(), http.StatusBadRequest)
				return
			}
			if len(stickerData) < 12 || string(stickerData[:4]) != "RIFF" || string(stickerData[8:12]) != "WEBP" {
				http.Error(w, "sticker file must be valid WebP", http.StatusBadRequest)
				return
			}
		}
		payload, _ := json.Marshal(req)
		operation := bridgeOperationFingerprint("rich_"+req.Action, string(payload), stickerDigest)
		reservedMessageID := client.GenerateMessageID()
		if reservedMessageID == "" {
			http.Error(w, "failed to allocate WhatsApp message identity", http.StatusServiceUnavailable)
			return
		}
		status, prior, reserved, err := messageStore.reserveBridgeOperationWithMessageID(req.IdempotencyKey, operation, string(reservedMessageID))
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, messageStore.bridgeOperationMessageID(req.IdempotencyKey))
			return
		}
		recipientJID, _ := parseRequiredJID(req.Recipient, "recipient")
		ctx, ctxCancel := outboundSendContext(90 * time.Second)
		defer ctxCancel()
		var message *waProto.Message
		var buildErr error
		switch req.Action {
		case "poll":
			message = client.BuildPollCreation(req.Question, req.Options, req.SelectableCount)
		case "poll_vote":
			storedSender, _, fromMe, deleted, lookupErr := messageStore.messageIdentity(req.SourceMessageID, req.SourceChatJID)
			senderJID, _ := parseUserJID(req.SourceSenderJID, "poll sender")
			if lookupErr != nil || deleted || !storedSenderMatchesJID(storedSender, senderJID) {
				buildErr = errors.New("poll source identity does not match the governed store")
				break
			}
			sourceChatJID, _ := parseRequiredJID(req.SourceChatJID, "source chat")
			message, buildErr = client.BuildPollVote(ctx, &types.MessageInfo{MessageSource: types.MessageSource{Chat: sourceChatJID, Sender: senderJID, IsFromMe: fromMe}, ID: req.SourceMessageID}, req.Options)
		case "contact":
			message = &waProto.Message{ContactMessage: &waProto.ContactMessage{DisplayName: proto.String(req.DisplayName), Vcard: proto.String(req.VCard)}}
		case "location":
			message = &waProto.Message{LocationMessage: &waProto.LocationMessage{DegreesLatitude: proto.Float64(req.Latitude), DegreesLongitude: proto.Float64(req.Longitude), Name: proto.String(req.LocationName), Address: proto.String(req.Address)}}
		case "sticker":
			upload, uploadErr := client.Upload(ctx, stickerData, whatsmeow.MediaImage)
			if uploadErr != nil {
				buildErr = uploadErr
				break
			}
			message = &waProto.Message{StickerMessage: &waProto.StickerMessage{URL: &upload.URL, DirectPath: &upload.DirectPath, MediaKey: upload.MediaKey, FileEncSHA256: upload.FileEncSHA256, FileSHA256: upload.FileSHA256, FileLength: &upload.FileLength, Mimetype: proto.String("image/webp"), IsAnimated: proto.Bool(req.Animated)}}
		case "forward_text":
			_, content, _, deleted, lookupErr := messageStore.messageIdentity(req.SourceMessageID, req.SourceChatJID)
			if lookupErr != nil || deleted || strings.TrimSpace(content) == "" {
				buildErr = errors.New("forward source text is unavailable in the governed store")
				break
			}
			message = &waProto.Message{ExtendedTextMessage: &waProto.ExtendedTextMessage{Text: proto.String(content), ContextInfo: &waProto.ContextInfo{IsForwarded: proto.Bool(true), ForwardingScore: proto.Uint32(1)}}}
		case "forward_media":
			message, buildErr = buildForwardedMediaMessage(ctx, client, messageStore, req.SourceChatJID, req.SourceMessageID, req.Caption)
		case "event":
			evtMsg := &waProto.EventMessage{
				Name:               proto.String(strings.TrimSpace(req.EventName)),
				Description:        proto.String(req.EventDescription),
				StartTime:          proto.Int64(req.EventStartTime),
				ExtraGuestsAllowed: proto.Bool(req.ExtraGuestsAllowed),
				IsCanceled:         proto.Bool(req.IsCanceled),
			}
			if req.EventEndTime > 0 {
				evtMsg.EndTime = proto.Int64(req.EventEndTime)
			}
			if strings.TrimSpace(req.EventJoinLink) != "" {
				evtMsg.JoinLink = proto.String(strings.TrimSpace(req.EventJoinLink))
			}
			message = &waProto.Message{EventMessage: evtMsg}
		}
		w.Header().Set("Content-Type", "application/json")
		if buildErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", buildErr.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": buildErr.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		response, sendErr := client.SendMessage(ctx, recipientJID, message, whatsmeow.SendRequestExtra{ID: reservedMessageID})
		if sendErr != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: "Delivery outcome is ambiguous; automatic retry blocked", DeliveryStatus: "ambiguous", IdempotencyKey: req.IdempotencyKey, MessageID: string(reservedMessageID)})
			return
		}
		messageID := string(response.ID)
		sender := ""
		if client.Store.ID != nil {
			sender = client.Store.ID.User
		}
		if err := messageStore.finishSentBridgeMessage(req.IdempotencyKey, "Rich message sent", messageID, recipientJID.String(), sender, message, response.Timestamp); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, messageID)
			return
		}
		json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: "Rich message sent", DeliveryStatus: "sent", IdempotencyKey: req.IdempotencyKey, MessageID: messageID})
	})

	// Subscriber-side Channel reads with bounded, transport-secret-free output.
	mux.HandleFunc("/api/channel", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		action := r.URL.Query().Get("action")
		w.Header().Set("Content-Type", "application/json")
		// Bound upstream IQ waits below the MCP client's 20-second read timeout.
		// WhatsApp may leave unsupported newsletter update queries unanswered;
		// request cancellation prevents abandoned handlers and goroutine buildup.
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		var result interface{}
		var err error
		switch action {
		case "list":
			var items []*types.NewsletterMetadata
			items, err = client.GetSubscribedNewsletters(ctx)
			public := make([]map[string]interface{}, 0, len(items))
			for _, item := range items {
				public = append(public, publicNewsletterMetadata(item))
			}
			result = public
		case "info":
			var jid types.JID
			jid, err = parseChannelJID(r.URL.Query().Get("channel_jid"))
			if err == nil {
				var item *types.NewsletterMetadata
				item, err = client.GetNewsletterInfo(ctx, jid)
				result = publicNewsletterMetadata(item)
			}
		case "invite":
			code := strings.TrimSpace(r.URL.Query().Get("invite_code"))
			if code == "" || len(code) > 256 {
				err = errors.New("bounded channel invite code is required")
			} else {
				var item *types.NewsletterMetadata
				item, err = client.GetNewsletterInfoWithInvite(ctx, code)
				result = publicNewsletterMetadata(item)
			}
		case "messages", "updates":
			var jid types.JID
			jid, err = parseChannelJID(r.URL.Query().Get("channel_jid"))
			if err != nil {
				break
			}
			count := 50
			if raw := r.URL.Query().Get("count"); raw != "" {
				count, err = strconv.Atoi(raw)
			}
			if err == nil && (count < 1 || count > 100) {
				err = errors.New("count must be between 1 and 100")
			}
			if err == nil && action == "messages" {
				before := 0
				if raw := r.URL.Query().Get("before_server_id"); raw != "" {
					before, err = strconv.Atoi(raw)
				}
				if before < 0 {
					err = errors.New("before server ID must be non-negative")
				}
				if err == nil {
					var items []*types.NewsletterMessage
					items, err = client.GetNewsletterMessages(ctx, jid, &whatsmeow.GetNewsletterMessagesParams{Count: count, Before: before})
					result = publicNewsletterMessages(items)
				}
			} else if err == nil {
				after := 0
				if raw := r.URL.Query().Get("after_server_id"); raw != "" {
					after, err = strconv.Atoi(raw)
				}
				var since time.Time
				if raw := r.URL.Query().Get("since"); raw != "" && err == nil {
					since, err = time.Parse(time.RFC3339, raw)
				}
				if after < 0 {
					err = errors.New("after server ID must be non-negative")
				}
				if err == nil {
					var items []*types.NewsletterMessage
					items, err = client.GetNewsletterMessageUpdates(ctx, jid, &whatsmeow.GetNewsletterUpdatesParams{Count: count, Since: since, After: after})
					result = publicNewsletterMessages(items)
				}
			}
		default:
			err = errors.New("unsupported channel read action")
		}
		if err != nil {
			status := http.StatusUnprocessableEntity
			message := err.Error()
			if errors.Is(err, context.DeadlineExceeded) || errors.Is(ctx.Err(), context.DeadlineExceeded) {
				status = http.StatusGatewayTimeout
				message = "WhatsApp Channel read timed out before a protocol response"
			}
			w.WriteHeader(status)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": message})
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "result": result})
	})

	// Subscriber-side Channel mutations with exact payload idempotency.
	mux.HandleFunc("/api/channel/action", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req ChannelActionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateChannelActionRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		payload, _ := json.Marshal(req)
		operation := bridgeOperationFingerprint("channel_"+req.Action, string(payload))
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, "")
			return
		}
		jid, _ := parseChannelJID(req.ChannelJID)
		ctx, ctxCancel := requestIQContext(r, iqReadTimeout())
		defer ctxCancel()
		result := map[string]interface{}{}
		switch req.Action {
		case "follow":
			err = client.FollowNewsletter(ctx, jid)
		case "unfollow":
			err = client.UnfollowNewsletter(ctx, jid)
		case "mute":
			err = client.NewsletterToggleMute(ctx, jid, req.Muted)
		case "view":
			serverIDs := make([]types.MessageServerID, len(req.ServerIDs))
			copy(serverIDs, req.ServerIDs)
			err = client.NewsletterMarkViewed(ctx, jid, serverIDs)
		case "react":
			err = client.NewsletterSendReaction(ctx, jid, req.ServerID, req.Reaction, types.MessageID(req.ReactionMessage))
		case "subscribe":
			var duration time.Duration
			duration, err = client.NewsletterSubscribeLiveUpdates(ctx, jid)
			result["duration_seconds"] = int(duration.Seconds())
		}
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", err.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		if err = messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", "Channel action completed", ""); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, "")
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "message": "Channel action completed", "delivery_status": "sent", "idempotency_key": req.IdempotencyKey, "result": result})
	})

	// Status audience read; no mutation is inferred from app-state protobufs.
	mux.HandleFunc("/api/status/privacy", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		privacy, err := client.GetStatusPrivacy(ctx)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error()})
			return
		}
		result := make([]map[string]interface{}, 0, len(privacy))
		for _, item := range privacy {
			members := make([]string, 0, len(item.List))
			for _, jid := range item.List {
				members = append(members, jid.String())
			}
			result = append(result, map[string]interface{}{"type": item.Type, "is_default": item.IsDefault, "members": members})
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "privacy": result})
	})

	// Exact Status post/view/reaction operations reconciled against the governed store.
	mux.HandleFunc("/api/status/action", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req StatusActionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateStatusActionRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		payload, _ := json.Marshal(req)
		operation := bridgeOperationFingerprint("status_"+req.Action, string(payload))
		if req.Action == "post_text" {
			reservedID := client.GenerateMessageID()
			if reservedID == "" {
				http.Error(w, "failed to allocate WhatsApp Status message ID", http.StatusServiceUnavailable)
				return
			}
			status, prior, reserved, err := messageStore.reserveBridgeOperationWithMessageID(req.IdempotencyKey, operation, string(reservedID))
			if err != nil {
				http.Error(w, err.Error(), http.StatusConflict)
				return
			}
			if !reserved {
				writeOperationReplay(w, status, prior, req.IdempotencyKey, messageStore.bridgeOperationMessageID(req.IdempotencyKey))
				return
			}
			bg := req.BackgroundARGB
			if bg == 0 {
				bg = 0xFF0F766E
			}
			font := waProto.ExtendedTextMessage_FontType(req.Font)
			msg := &waProto.Message{
				ExtendedTextMessage: &waProto.ExtendedTextMessage{
					Text:           proto.String(req.Text),
					BackgroundArgb: proto.Uint32(bg),
					TextArgb:       proto.Uint32(0xFFFFFFFF),
					Font:           &font,
				},
			}
			w.Header().Set("Content-Type", "application/json")
			statusSendCtx, statusSendCancel := outboundSendContext(90 * time.Second)
			resp, sendErr := client.SendMessage(statusSendCtx, types.StatusBroadcastJID, msg, whatsmeow.SendRequestExtra{ID: reservedID})
			statusSendCancel()
			if sendErr != nil {
				_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", sendErr.Error(), "")
				w.WriteHeader(http.StatusUnprocessableEntity)
				json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": sendErr.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
				return
			}
			sender := ""
			if client.Store.ID != nil {
				sender = client.Store.ID.User
			}
			if err := messageStore.finishSentBridgeMessage(req.IdempotencyKey, "Status published", string(resp.ID), types.StatusBroadcastJID.String(), sender, msg, resp.Timestamp); err != nil {
				writeOperationReplay(w, "pending", "", req.IdempotencyKey, string(resp.ID))
				return
			}
			json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "message": "Status published", "delivery_status": "sent", "idempotency_key": req.IdempotencyKey, "message_id": string(resp.ID)})
			return
		}
		storedSender, timestamp, deleted, err := messageStore.statusMessageIdentity(req.MessageID)
		senderJID, _ := parseUserJID(req.SenderJID, "Status sender")
		if err != nil || deleted || !storedSenderMatchesJID(storedSender, senderJID) {
			http.Error(w, "Status identity does not match the governed store", http.StatusConflict)
			return
		}
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, messageStore.bridgeOperationMessageID(req.IdempotencyKey))
			return
		}
		ctx, ctxCancel := requestIQContext(r, iqReadTimeout())
		defer ctxCancel()
		messageID := ""
		if req.Action == "view" {
			err = client.MarkRead(ctx, []types.MessageID{req.MessageID}, timestamp, types.StatusBroadcastJID, senderJID)
		} else {
			var response whatsmeow.SendResponse
			response, err = client.SendMessage(ctx, types.StatusBroadcastJID, client.BuildReaction(types.StatusBroadcastJID, senderJID, req.MessageID, req.Reaction))
			messageID = string(response.ID)
		}
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", err.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		if err = messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", "Status action completed", messageID); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, messageID)
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "message": "Status action completed", "delivery_status": "sent", "idempotency_key": req.IdempotencyKey, "message_id": messageID})
	})

	// Incoming-call rejection is limited to exact one-to-one offers recorded locally.
	mux.HandleFunc("/api/call/reject", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req RejectCallRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateRejectCallRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		recordedCaller, err := messageStore.callOfferIdentity(req.CallID)
		callerJID, _ := parseUserJID(req.CallerJID, "caller")
		if err != nil || recordedCaller.String() != callerJID.String() {
			http.Error(w, "call identity does not match a recorded incoming offer", http.StatusConflict)
			return
		}
		operation := bridgeOperationFingerprint("reject_call", req.CallID, req.CallerJID)
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, "")
			return
		}
		rejectCtx, rejectCancel := requestIQContext(r, iqReadTimeout())
		err = client.RejectCall(rejectCtx, recordedCaller, req.CallID)
		rejectCancel()
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", err.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": err.Error(), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		_ = messageStore.recordCallEvent("local_reject", types.BasicCallMeta{CallID: req.CallID, CallCreator: recordedCaller, Timestamp: time.Now()}, "", "owner_rejected")
		if err = messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", "Incoming call rejected", ""); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, "")
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "message": "Incoming call rejected", "delivery_status": "rejected", "idempotency_key": req.IdempotencyKey})
	})

	// Handler for group info
	mux.HandleFunc("/api/group/info", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		groupJIDStr := r.URL.Query().Get("group_jid")
		if groupJIDStr == "" {
			http.Error(w, "group_jid query param is required", http.StatusBadRequest)
			return
		}
		groupJID, err := types.ParseJID(groupJIDStr)
		if err != nil {
			http.Error(w, "Invalid group JID", http.StatusBadRequest)
			return
		}
		ctx, cancel := requestIQContext(r, iqReadTimeout())
		defer cancel()
		info, err := client.GetGroupInfo(ctx, groupJID)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "error": err.Error()})
		} else {
			json.NewEncoder(w).Encode(map[string]interface{}{"success": true, "info": info})
		}
	})

	// Handler for requesting older history sync from phone
	mux.HandleFunc("/api/history/request", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req RequestHistorySyncPayload
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		count := req.Count
		if count <= 0 {
			count = 50
		}
		if count > 1000 {
			count = 1000
		}
		chatJID, err := types.ParseJID(req.ChatJID)
		if err != nil {
			http.Error(w, "Invalid chat JID", http.StatusBadRequest)
			return
		}
		lastKnown := &types.MessageInfo{
			MessageSource: types.MessageSource{
				Chat:     chatJID,
				Sender:   chatJID,
				IsFromMe: false,
			},
			ID: req.MessageID,
		}
		historyMsg := client.BuildHistorySyncRequest(lastKnown, count)
		iqCtx, iqCancel := requestIQContext(r, iqReadTimeout())
		_, err = client.SendPeerMessage(iqCtx, historyMsg)
		iqCancel()
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusInternalServerError)
			json.NewEncoder(w).Encode(SendMessageResponse{Success: false, Message: fmt.Sprintf("Failed to request history sync: %v", err)})
		} else {
			json.NewEncoder(w).Encode(SendMessageResponse{Success: true, Message: fmt.Sprintf("Requested %d older messages from phone for %s", count, req.ChatJID)})
		}
	})

	registerExtensionRoutes(mux, client, messageStore, newBridgeLogger(activeBridgeLogSink.Load(), "Extensions", "WARN"))
	registerReadRoutes(mux, client, messageStore)

	server := &http.Server{
		Addr:              listener.Addr().String(),
		Handler:           secureBridgeHandler(mux, bridgeToken),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      2 * time.Minute,
		IdleTimeout:       30 * time.Second,
	}

	serverExit := make(chan error, 2)
	go func() { serverExit <- server.Serve(listener) }()
	if udsListener != nil {
		go func() {
			if err := server.Serve(udsListener); err != nil && !errors.Is(err, http.ErrServerClosed) {
				serverExit <- err
			}
		}()
	}
	return server, serverExit, nil
}

func secureBridgeHandler(next http.Handler, bridgeToken string) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Body != nil {
			r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		}
		if r.URL.Path != "/api/status" {
			provided := r.Header.Get("X-BOB-Bridge-Token")
			if bridgeToken == "" {
				http.Error(w, "Bridge mutations are disabled until a private token is configured", http.StatusServiceUnavailable)
				return
			}
			if subtle.ConstantTimeCompare([]byte(provided), []byte(bridgeToken)) != 1 {
				http.Error(w, "Unauthorized", http.StatusUnauthorized)
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}

func main() {
	os.Exit(runBridge())
}

// runBridge returns a non-zero code on every failure so supervisors restart cleanly.
func runBridge() int {
	cfg, err := parseBridgeConfig(os.Args[1:], os.Getenv)
	if err != nil {
		fmt.Fprintf(os.Stderr, "Invalid bridge configuration: %v\n", err)
		return 2
	}
	if cfg.showHelp {
		fmt.Print(bridgeUsageText())
		return 0
	}
	if cfg.showVersion {
		fmt.Printf("bob-whatsapp-bridge %s\n", bridgeVersion)
		return 0
	}
	if cfg.printConfig {
		encoded, _ := json.MarshalIndent(map[string]interface{}{
			"bridge_version": bridgeVersion,
			"store_dir":      cfg.storeDir,
			"store_id":       bridgeStoreFingerprint(cfg.storeDir),
			"port":           cfg.port,
			"uds_path":       cfg.udsPath,
			"runtime_file":   cfg.runtimeFile,
			"token_file":     cfg.tokenFile,
			"log_file":       cfg.logFile,
			"proxy_url":      cfg.proxyURL,
			"qr_web":         cfg.qrWeb,
			"pair_only":      cfg.pairOnly,
			"pair_sync_wait": cfg.pairSyncWait.String(),
		}, "", "  ")
		fmt.Println(string(encoded))
		return 0
	}

	logSink, logErr := openRotatingLogSink(cfg.logFile, defaultMaxLogBytes)
	if logErr != nil {
		fmt.Fprintf(os.Stderr, "Failed to open rotating log file %q: %v\n", cfg.logFile, logErr)
		return 1
	}
	if logSink != nil {
		activeBridgeLogSink.Store(logSink)
		defer func() {
			activeBridgeLogSink.Store(nil)
			_ = logSink.Close()
		}()
	}

	// Set up logger
	logger := newBridgeLogger(logSink, "Client", "WARN")
	logger.Infof("Starting WhatsApp client...")

	// Create database connection for storing session data
	dbLog := newBridgeLogger(logSink, "Database", "WARN")

	// Create directory for database if it doesn't exist
	if err := ensurePrivateDir(cfg.storeDir); err != nil {
		logger.Errorf("Failed to create store directory: %v", err)
		return 1
	}

	sessionDSN, err := sqliteFileDSN(filepath.Join(cfg.storeDir, "whatsapp.db"), true, 10000)
	if err != nil {
		logger.Errorf("Failed to build session database DSN: %v", err)
		return 1
	}

	sessionDB, err := sql.Open(sqliteDriverName, sessionDSN)
	if err != nil {
		logger.Errorf("Failed to connect to database: %v", err)
		return 1
	}
	sessionDB.SetMaxOpenConns(1)
	container := sqlstore.NewWithDB(sessionDB, sqliteDriverName, dbLog)
	if err := container.Upgrade(context.Background()); err != nil {
		_ = sessionDB.Close()
		logger.Errorf("Failed to upgrade session database: %v", err)
		return 1
	}
	defer func() {
		_, _ = sessionDB.Exec(`PRAGMA wal_checkpoint(TRUNCATE)`)
		_ = container.Close()
	}()

	// Get device store - This contains session information
	deviceStore, err := container.GetFirstDevice(context.Background())
	if err != nil {
		if err == sql.ErrNoRows {
			// No device exists, create one
			deviceStore = container.NewDevice()
			logger.Infof("Created new device")
		} else {
			logger.Errorf("Failed to get device: %v", err)
			return 1
		}
	}

	if deviceStore.ID == nil && !isatty.IsTerminal(os.Stdout.Fd()) && !isatty.IsCygwinTerminal(os.Stdout.Fd()) && !cfg.qrWeb {
		logger.Errorf("No linked session. Run 'bob-whatsapp pair' in a terminal before starting supervision.")
		return 1
	}

	// Create client instance
	client := whatsmeow.NewClient(deviceStore, logger)
	if client == nil {
		logger.Errorf("Failed to create WhatsApp client")
		return 1
	}
	client.EnableAutoReconnect = true
	client.InitialAutoReconnect = true
	client.UseRetryMessageStore = true
	if cfg.proxyURL != "" {
		if err := client.SetProxyAddress(cfg.proxyURL); err != nil {
			logger.Errorf("Failed to configure bridge proxy: %v", err)
			return 1
		}
	}

	// Initialize message store
	messageStore, err := NewMessageStoreAt(cfg.storeDir)
	if err != nil {
		logger.Errorf("Failed to initialize message store: %v", err)
		return 1
	}
	defer messageStore.Close()

	fatalExit := make(chan string, 1)
	var offlineSyncOnce sync.Once
	offlineSyncDone := make(chan struct{})
	signalOfflineSyncDone := func() {
		offlineSyncOnce.Do(func() {
			close(offlineSyncDone)
		})
	}
	authConnected := make(chan struct{}, 1)

	// Setup event handling for messages and history sync
	handlerID := client.AddEventHandler(func(evt interface{}) {
		switch v := evt.(type) {
		case *events.Message:
			rawChat, rawSender, rawSenderAlt, rawRecipientAlt := v.Info.Chat, v.Info.Sender, v.Info.SenderAlt, v.Info.RecipientAlt
			canonicalizeMessageSource(context.Background(), client, &v.Info.MessageSource)
			messageStore.recordMessageSourceIdentities(
				v.Info.IsGroup, v.Info.IsFromMe,
				v.Info.Chat, v.Info.Sender,
				rawChat, rawSender, rawSenderAlt, rawRecipientAlt,
				v.Info.PushName,
			)
			// Process regular messages
			handleMessage(client, messageStore, v, logger)

		case *events.HistorySync:
			var rawConversationIDs []string
			if v.Data != nil {
				rawConversationIDs = make([]string, len(v.Data.Conversations))
				for idx, conv := range v.Data.Conversations {
					if conv != nil && conv.ID != nil {
						rawConversationIDs[idx] = *conv.ID
					}
				}
			}
			canonicalizeHistorySync(context.Background(), client, v)
			if v.Data != nil {
				for idx, conv := range v.Data.Conversations {
					if conv != nil && conv.ID != nil && *conv.ID != "" {
						canonID := *conv.ID
						if !strings.HasSuffix(canonID, "@g.us") && !strings.HasSuffix(canonID, "@broadcast") && !strings.HasSuffix(canonID, "@newsletter") {
							_ = messageStore.upsertContactIdentity(canonID, canonID, classifyIdentityKind(canonID), "")
							if idx < len(rawConversationIDs) && rawConversationIDs[idx] != "" && rawConversationIDs[idx] != canonID {
								_ = messageStore.upsertContactIdentity(canonID, rawConversationIDs[idx], classifyIdentityKind(rawConversationIDs[idx]), "")
							}
						}
					}
				}
			}
			// Process history sync events
			convCount := 0
			if v.Data != nil {
				convCount = len(v.Data.Conversations)
			}
			_ = messageStore.recordBridgeEvent("history_sync_received", fmt.Sprintf("conversations=%d", convCount))
			handleHistorySync(client, messageStore, v, logger)
			if convCount > 0 {
				messageStore.publishAgentEvent("sync", "", "", "", time.Now().UTC())
			}

		case *events.Connected:
			logger.Infof("Connected to WhatsApp")
			if err := messageStore.recordBridgeEvent("connected", ""); err != nil {
				logger.Errorf("Failed to record connection event: %v", err)
			}
			select {
			case authConnected <- struct{}{}:
			default:
			}

		case *events.Disconnected:
			logger.Warnf("Disconnected from WhatsApp")
			_ = messageStore.recordBridgeEvent("disconnected", "")

		case *events.LoggedOut:
			logger.Warnf("Device logged out, please scan QR code to log in again")
			_ = messageStore.recordBridgeEvent("logged_out", fmt.Sprintf("on_connect=%t reason=%d", v.OnConnect, v.Reason))
			select {
			case fatalExit <- "logged out":
			default:
			}

		case *events.Receipt:
			canonicalizeMessageSource(context.Background(), client, &v.MessageSource)
			if err := messageStore.recordReceipt(v); err != nil {
				logger.Errorf("Failed to store message receipt: %v", err)
			}

		case *events.CallOffer:
			if err := messageStore.recordCallEvent("offer", v.BasicCallMeta, "", ""); err != nil {
				logger.Errorf("Failed to store call offer: %v", err)
			}

		case *events.CallOfferNotice:
			if err := messageStore.recordCallEvent("offer_notice", v.BasicCallMeta, v.Media, v.Type); err != nil {
				logger.Errorf("Failed to store call offer notice: %v", err)
			}

		case *events.CallAccept:
			_ = messageStore.recordCallEvent("accept", v.BasicCallMeta, "", "")

		case *events.CallPreAccept:
			_ = messageStore.recordCallEvent("preaccept", v.BasicCallMeta, "", "")

		case *events.CallTransport:
			_ = messageStore.recordCallEvent("transport", v.BasicCallMeta, "", "")

		case *events.CallRelayLatency:
			_ = messageStore.recordCallEvent("relay_latency", v.BasicCallMeta, "", "")

		case *events.CallTerminate:
			_ = messageStore.recordCallEvent("terminate", v.BasicCallMeta, "", v.Reason)

		case *events.CallReject:
			_ = messageStore.recordCallEvent("remote_reject", v.BasicCallMeta, "", "")

		case *events.OfflineSyncPreview:
			detail := fmt.Sprintf("total=%d messages=%d receipts=%d", v.Total, v.Messages, v.Receipts)
			_ = messageStore.recordBridgeEvent("offline_sync_preview", detail)

		case *events.OfflineSyncCompleted:
			_ = messageStore.recordBridgeEvent("offline_sync_completed", fmt.Sprintf("count=%d", v.Count))
			gapFillOnce.Do(func() {
				go func() {
					defer signalOfflineSyncDone()
					syncAddressBookContacts(client, messageStore, logger)
					resolveUnnamedChats(client, messageStore, logger)
					messageStore.publishAgentEvent("sync", "", "", "", time.Now().UTC())
					requestGapFill(client, messageStore, logger, gapFillMaxRequests)
				}()
			})

		case *events.Contact:
			if v.Action != nil && !v.JID.IsEmpty() {
				canon := canonicalUserJID(context.Background(), client, v.JID, types.EmptyJID)
				name := strings.TrimSpace(v.Action.GetFullName())
				if name == "" {
					name = strings.TrimSpace(v.Action.GetFirstName())
				}
				if name != "" {
					canonStr := normalizeNonADJIDString(canon)
					rawStr := normalizeNonADJIDString(v.JID)
					_ = messageStore.upsertContactIdentity(canonStr, canonStr, classifyIdentityKind(canonStr), name)
					if rawStr != "" && rawStr != canonStr {
						_ = messageStore.upsertContactIdentity(canonStr, rawStr, classifyIdentityKind(rawStr), name)
					}
					_, _ = messageStore.db.Exec(`UPDATE chats SET name = ? WHERE jid = ?`, name, canonStr)
				}
			}

		case *events.PushName:
			if !v.JID.IsEmpty() && strings.TrimSpace(v.NewPushName) != "" {
				canon := canonicalUserJID(context.Background(), client, v.JID, v.JIDAlt)
				canonStr := normalizeNonADJIDString(canon)
				rawStr := normalizeNonADJIDString(v.JID)
				_ = messageStore.upsertContactIdentity(canonStr, canonStr, classifyIdentityKind(canonStr), v.NewPushName)
				if rawStr != "" && rawStr != canonStr {
					_ = messageStore.upsertContactIdentity(canonStr, rawStr, classifyIdentityKind(rawStr), v.NewPushName)
				}
			}

		case *events.StreamReplaced:
			logger.Warnf("WhatsApp session replaced by another process")
			_ = messageStore.recordBridgeEvent("stream_replaced", "duplicate session detected")
			select {
			case fatalExit <- "stream replaced by another session":
			default:
			}

		case *events.ClientOutdated:
			logger.Errorf("WhatsApp rejected this outdated client; update go.mau.fi/whatsmeow and rebuild")
			_ = messageStore.recordBridgeEvent("client_outdated", "upgrade whatsmeow before reconnecting")
			select {
			case fatalExit <- "client outdated":
			default:
			}

		case *events.TemporaryBan:
			logger.Errorf("WhatsApp temporary ban: %s", v.String())
			_ = messageStore.recordBridgeEvent("temporary_ban", v.String())

		case *events.ConnectFailure:
			logger.Errorf("WhatsApp connection failure: %s", v.PermanentDisconnectDescription())
			_ = messageStore.recordBridgeEvent("connect_failure", v.PermanentDisconnectDescription())

		case *events.MediaRetry:
			handleMediaRetryEvent(messageStore, v, logger)

		case *events.DeleteForMe:
			_ = messageStore.markMessageDeletedLocal(v.MessageID, v.ChatJID.String(), v.Timestamp)
		}
	})

	// Connect to WhatsApp
	var webQR *qrWebServer
	defer func() {
		if webQR != nil {
			webQR.Close()
		}
	}()
	justPaired := client.Store.ID == nil
	if justPaired {
		var pairErr error
		webQR, pairErr = pairInTerminal(client, cfg.phone, cfg.qrWeb)
		if pairErr != nil {
			logger.Errorf("WhatsApp pairing failed: %v", pairErr)
			client.Disconnect()
			return 1
		}
	} else {
		err = client.Connect()
		if err != nil {
			logger.Errorf("Failed to connect: %v", err)
			return 1
		}
	}

	if justPaired || cfg.pairOnly {
		authTimeout := 30 * time.Second
		if justPaired {
			// Post-QR pairing always triggers a WhatsApp 515 stream restart before login completes.
			authTimeout = 45 * time.Second
		}
		if err := waitForAuthenticatedSession(func() bool {
			return client.IsConnected() && client.IsLoggedIn()
		}, authConnected, fatalExit, authTimeout); err != nil {
			logger.Errorf("Failed to establish an authenticated WhatsApp connection: %v", err)
			if webQR != nil {
				webQR.MarkFailed(err.Error())
				webQR.WaitFailedScreenServed(1500 * time.Millisecond)
			}
			client.RemoveEventHandler(handlerID)
			client.Disconnect()
			return 1
		}
	} else {
		// Brief grace window for fast handshakes, while never failing daemon startup on transient
		// reconnect waits so local reads and whatsmeow exponential backoff remain active.
		_ = waitForAuthenticatedSession(func() bool {
			return client.IsConnected() && client.IsLoggedIn()
		}, authConnected, fatalExit, 3*time.Second)
		select {
		case reason := <-fatalExit:
			logger.Errorf("Exiting for supervised restart: %s", reason)
			client.RemoveEventHandler(handlerID)
			client.Disconnect()
			return 3
		default:
		}
	}
	if webQR != nil {
		webQR.MarkPaired()
		webQR.WaitPairedScreenServed(2 * time.Second)
		webQR.Close()
		webQR = nil
	}
	if cfg.pairOnly {
		if cfg.pairSyncWait > 0 {
			fmt.Printf("WhatsApp linked! Waiting up to %s for initial contacts & recent history sync...\n", cfg.pairSyncWait)
			pairExitChan := make(chan os.Signal, 1)
			signal.Notify(pairExitChan, os.Interrupt, syscall.SIGTERM)
			select {
			case <-offlineSyncDone:
			case <-time.After(cfg.pairSyncWait):
			case <-pairExitChan:
			}
			signal.Stop(pairExitChan)
			var syncedChats, syncedMsgs, syncedContacts int
			_ = messageStore.db.QueryRow(`SELECT COUNT(*) FROM chats`).Scan(&syncedChats)
			_ = messageStore.db.QueryRow(`SELECT COUNT(*) FROM messages`).Scan(&syncedMsgs)
			_ = messageStore.db.QueryRow(`SELECT COUNT(*) FROM contact_identities`).Scan(&syncedContacts)
			fmt.Printf("Initial local snapshot ready (%d chats, %d messages, %d contacts).\n", syncedChats, syncedMsgs, syncedContacts)
		}
		fmt.Println("Pairing verified. The supervised bridge can now be started.")
		client.RemoveEventHandler(handlerID)
		client.Disconnect()
		return 0
	}

	server, serverExit, err := startRESTServerWithUDS(client, messageStore, cfg.port, loadBridgeToken(cfg.tokenFile), cfg.udsPath)
	if err != nil {
		logger.Errorf("Could not bind the loopback REST API: %v", err)
		client.RemoveEventHandler(handlerID)
		client.Disconnect()
		return 1
	}
	shutdownServer := func() {
		shutdownCtx, shutdownCancel := context.WithTimeout(context.Background(), 3*time.Second)
		_ = server.Shutdown(shutdownCtx)
		shutdownCancel()
		_ = server.Close()
	}
	defer client.RemoveEventHandler(handlerID)
	defer shutdownServer()
	defer removeUDSSocketFile(cfg.udsPath)

	if err := writeRuntimeFileWithUDS(cfg.runtimeFile, server.Addr, cfg.storeDir, cfg.udsPath); err != nil {
		logger.Errorf("Failed to write bridge runtime metadata: %v", err)
		client.Disconnect()
		return 1
	}
	defer removeRuntimeFile(cfg.runtimeFile)

	stopMaint := make(chan struct{})
	defer close(stopMaint)
	go startPeriodicStoreMaintenance(stopMaint, 6*time.Hour, messageStore.db, sessionDB)

	// Create a channel to keep the main goroutine alive
	exitChan := make(chan os.Signal, 1)
	signal.Notify(exitChan, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(exitChan)

	if client.IsConnected() && client.IsLoggedIn() {
		fmt.Printf("WhatsApp authenticated; REST server listening at %s.\n", server.Addr)
	} else {
		fmt.Printf("WhatsApp reconnecting in background; REST server listening at %s.\n", server.Addr)
	}

	// Wait for termination signal, or a fatal session event
	select {
	case <-exitChan:
		fmt.Println("Disconnecting...")
		client.Disconnect()
		return 0
	case reason := <-fatalExit:
		logger.Errorf("Exiting without supervisor restart (%s); re-pair or ensure single bridge instance before restarting.", reason)
		client.Disconnect()
		return 0
	case err := <-serverExit:
		logger.Errorf("The loopback REST API stopped: %v", err)
		client.Disconnect()
		return 1
	}
}

func waitForAuthenticatedSession(
	isReady func() bool,
	authConnected <-chan struct{},
	fatalExit <-chan string,
	timeout time.Duration,
) error {
	if isReady() {
		return nil
	}
	deadline := time.NewTimer(timeout)
	defer deadline.Stop()
	ticker := time.NewTicker(100 * time.Millisecond)
	defer ticker.Stop()

	for {
		select {
		case <-authConnected:
			if isReady() {
				return nil
			}
		case <-ticker.C:
			if isReady() {
				return nil
			}
		case reason := <-fatalExit:
			return fmt.Errorf("session terminated during connect (%s)", reason)
		case <-deadline.C:
			return errors.New("timed out waiting for authenticated WhatsApp connection")
		}
	}
}

var errQRBatchExpired = errors.New("pairing code expired; retry in the terminal")

func shouldRenewQRBatch(err error, qrWeb bool, phone string, now time.Time, deadline time.Time) bool {
	return qrWeb && strings.TrimSpace(phone) == "" && errors.Is(err, errQRBatchExpired) && now.Add(5*time.Second).Before(deadline)
}

func pairInTerminal(client *whatsmeow.Client, phone string, qrWeb bool) (*qrWebServer, error) {
	enableUTF8VirtualConsole()
	normalizedPhone, phoneErr := normalizePairingPhone(phone)
	if phoneErr != nil {
		return nil, phoneErr
	}
	sigCtx, stopSignals := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stopSignals()
	pairingWindow := 3 * time.Minute
	if qrWeb && normalizedPhone == "" {
		// Keep browser QR pairing open across WhatsApp's ~2m QR batch resets.
		pairingWindow = 10 * time.Minute
	}
	overallDeadline := time.Now().Add(pairingWindow)
	fmt.Printf("Connecting to WhatsApp Web for device pairing (timeout: %s)...\n", pairingWindow)

	var webQR *qrWebServer
	if qrWeb && normalizedPhone == "" {
		var webErr error
		webQR, webErr = startQRWebServer()
		if webErr == nil {
			if openBrowserURL(webQR.url) {
				fmt.Printf("\nBrowser QR pairing page opened: %s\n", webQR.url)
			} else {
				fmt.Printf("\nBrowser QR pairing URL (open in browser): %s\n", webQR.url)
			}
		}
	}

	phoneCodeShown := false
	qrAttempt := 0
	for batch := 1; ; batch++ {
		if client.Store.ID != nil {
			return webQR, nil
		}
		batchCtx, batchCancel := context.WithDeadline(sigCtx, overallDeadline)
		updates, err := client.GetQRChannel(batchCtx)
		if err != nil {
			batchCancel()
			if webQR != nil {
				webQR.MarkFailed("could not initialize the pairing channel")
				webQR.WaitFailedScreenServed(1500 * time.Millisecond)
				webQR.Close()
			}
			return nil, errors.New("could not initialize the pairing channel")
		}
		if err := client.Connect(); err != nil {
			batchCancel()
			if webQR != nil {
				webQR.MarkFailed("could not connect to WhatsApp for pairing")
				webQR.WaitFailedScreenServed(1500 * time.Millisecond)
				webQR.Close()
			}
			return nil, errors.New("could not connect to WhatsApp for pairing")
		}
		err = waitForPairing(batchCtx, updates, func(code string) error {
			if normalizedPhone == "" {
				qrAttempt++
				if webQR != nil {
					_ = webQR.UpdateCode(code)
				}
				fmt.Printf("\n[Attempt %d] Scan this QR with WhatsApp → Settings → Linked Devices → Link a device:\n", qrAttempt)
				qrterminal.GenerateHalfBlock(code, qrterminal.L, os.Stdout)
				if webQR != nil {
					fmt.Printf("Prefer browser QR? Open: %s\n", webQR.url)
				} else {
					fmt.Println("Tip: if terminal blocks look misaligned, re-run with `--web` or `--phone <E164>`.")
				}
			} else if !phoneCodeShown {
				pairingCode, err := client.PairPhone(batchCtx, normalizedPhone, true, whatsmeow.PairClientChrome, defaultCompanionDisplayName())
				if err != nil {
					return errors.New("could not generate a phone pairing code")
				}
				fmt.Println("\nWhatsApp → Settings → Linked Devices → Link a device → Link with phone number instead")
				fmt.Printf("Enter pairing code: %s\n", pairingCode)
				phoneCodeShown = true
			}
			return nil
		})
		batchCancel()
		if err == nil {
			return webQR, nil
		}
		if shouldRenewQRBatch(err, qrWeb, normalizedPhone, time.Now(), overallDeadline) && sigCtx.Err() == nil {
			client.Disconnect()
			fmt.Printf("QR batch %d expired; renewing browser QR automatically (window remaining: %s)...\n", batch, time.Until(overallDeadline).Round(time.Second))
			time.Sleep(500 * time.Millisecond)
			continue
		}
		if errors.Is(err, context.Canceled) || sigCtx.Err() != nil {
			if webQR != nil {
				webQR.Close()
			}
			return nil, errors.New("pairing cancelled by signal")
		}
		if webQR != nil {
			webQR.MarkFailed(err.Error())
			webQR.WaitFailedScreenServed(1500 * time.Millisecond)
			webQR.Close()
		}
		return nil, err
	}
}

func waitForPairing(ctx context.Context, updates <-chan whatsmeow.QRChannelItem, showCode func(string) error) error {
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case update, open := <-updates:
			if !open {
				return errors.New("pairing channel closed before success")
			}
			switch update.Event {
			case whatsmeow.QRChannelEventCode:
				if err := showCode(update.Code); err != nil {
					return err
				}
			case whatsmeow.QRChannelSuccess.Event:
				return nil
			case whatsmeow.QRChannelTimeout.Event:
				return errQRBatchExpired
			case whatsmeow.QRChannelClientOutdated.Event:
				return errors.New("WhatsApp rejected the bridge version")
			default:
				return errors.New("WhatsApp did not complete pairing")
			}
		}
	}
}

// GetChatName determines the appropriate name for a chat based on JID and other info
func GetChatName(client *whatsmeow.Client, messageStore *MessageStore, jid types.JID, chatJID string, conversation interface{}, sender string, logger waLog.Logger) string {
	// First, check if chat already exists in database with a name
	var existingName string
	err := messageStore.db.QueryRow("SELECT COALESCE(name, '') FROM chats WHERE jid = ?", chatJID).Scan(&existingName)
	if err == nil && existingName != "" && !isUnresolvedChatName(existingName, jid) {
		// Chat exists with a name, use that
		logger.Infof("Using existing local chat metadata")
		return existingName
	}

	// Need to determine chat name
	var name string

	if jid.Server == "g.us" {
		// This is a group chat
		logger.Infof("Resolving group metadata")

		if name == "" && conversation != nil {
			name = extractConversationDisplayName(conversation)
		}
		if name == "" {
			infoCtx, infoCancel := context.WithTimeout(context.Background(), 10*time.Second)
			groupInfo, err := client.GetGroupInfo(infoCtx, jid)
			infoCancel()
			if err == nil && groupInfo.Name != "" {
				name = groupInfo.Name
			} else {
				// Fallback name for groups
				name = fmt.Sprintf("Group %s", jid.User)
			}
		}

		logger.Infof("Resolved group metadata")
	} else {
		// This is an individual contact
		logger.Infof("Resolving contact metadata")

		lookupCtx, lookupCancel := context.WithTimeout(context.Background(), 10*time.Second)
		resolved := resolveContactName(lookupCtx, client, jid)
		lookupCancel()
		if resolved != "" {
			name = resolved
		} else if existingName != "" {
			name = existingName
		} else if convName := extractConversationDisplayName(conversation); convName != "" {
			name = convName
		} else if sender != "" {
			// Fallback to sender
			name = sender
		} else {
			// Last fallback to JID
			name = jid.User
		}

		logger.Infof("Resolved contact metadata")
	}

	return name
}

// Handle history sync events
func handleHistorySync(client *whatsmeow.Client, messageStore *MessageStore, historySync *events.HistorySync, logger waLog.Logger) {
	fmt.Printf("Received history sync event with %d conversations\n", len(historySync.Data.Conversations))

	syncedCount := 0
	for _, conversation := range historySync.Data.Conversations {
		// Parse JID from the conversation
		if conversation.ID == nil {
			continue
		}

		chatJID := *conversation.ID

		// Try to parse the JID
		jid, err := types.ParseJID(chatJID)
		if err != nil {
			logger.Warnf("Failed to parse a history-sync chat identifier: %v", err)
			continue
		}

		// Get appropriate chat name by passing the history sync conversation directly
		name := GetChatName(client, messageStore, jid, chatJID, conversation, "", logger)

		// Process messages inside one SQLite transaction per conversation so large initial syncs commit cleanly.
		messages := conversation.Messages
		if len(messages) > 0 {
			latestTimestamp := time.Time{}
			if lastTS := conversation.GetLastMsgTimestamp(); lastTS != 0 {
				latestTimestamp = time.Unix(int64(lastTS), 0).UTC()
			}
			for _, candidate := range messages {
				if candidate == nil || candidate.Message == nil {
					continue
				}
				if ts := candidate.Message.GetMessageTimestamp(); ts != 0 {
					candTime := time.Unix(int64(ts), 0).UTC()
					if latestTimestamp.IsZero() || candTime.After(latestTimestamp) {
						latestTimestamp = candTime
					}
				}
			}
			if latestTimestamp.IsZero() {
				latestTimestamp = time.Now().UTC()
			}

			convTx, txErr := messageStore.db.Begin()
			if txErr != nil {
				logger.Warnf("Failed to open history transaction: %v", txErr)
				storeHealth.failed(messageStore, txErr)
				continue
			}
			if chatErr := storeChatTx(convTx, chatJID, name, latestTimestamp); chatErr != nil {
				_ = convTx.Rollback()
				logger.Warnf("Failed to store history chat: %v", chatErr)
				storeHealth.failed(messageStore, chatErr)
				continue
			}

			convSynced := 0
			// Store messages
			for _, msg := range messages {
				if msg == nil || msg.Message == nil {
					continue
				}

				// Extract text content
				var content string
				semantics := MessageSemantics{PayloadJSON: "{}"}
				if msg.Message.Message != nil {
					content = extractTextContent(msg.Message.Message)
					semantics = extractMessageSemantics(msg.Message.Message)
					if content == "" {
						content = semantics.SearchText
					}
				}

				// Extract media info
				var mediaType, filename, url string
				var mediaKey, fileSHA256, fileEncSHA256 []byte
				var fileLength uint64

				if msg.Message.Message != nil {
					mediaType, filename, url, mediaKey, fileSHA256, fileEncSHA256, fileLength = extractMediaInfo(msg.Message.Message)
				}

				// Skip messages with no content and no media
				if content == "" && mediaType == "" && semantics.Kind == "" {
					continue
				}

				// Determine normalized sender (resolving LID / AD device suffixes on group participants)
				var sender string
				isFromMe := false
				if msg.Message.Key != nil {
					if msg.Message.Key.FromMe != nil {
						isFromMe = *msg.Message.Key.FromMe
					}
					if !isFromMe && msg.Message.Key.Participant != nil && strings.TrimSpace(*msg.Message.Key.Participant) != "" {
						rawPart := strings.TrimSpace(*msg.Message.Key.Participant)
						sender = rawPart
						var canonicalPartJID types.JID
						if parsedPart, parseErr := types.ParseJID(rawPart); parseErr == nil && !parsedPart.IsEmpty() {
							canonicalPartJID = canonicalUserJID(context.Background(), client, parsedPart, types.EmptyJID)
							canonicalPartJID = types.NewJID(canonicalPartJID.User, canonicalPartJID.Server)
							if canonicalPartJID.User != "" {
								sender = canonicalPartJID.User
							}
						} else if colon := strings.IndexByte(rawPart, ':'); colon > 0 {
							sender = rawPart[:colon]
						}
						if pushName := strings.TrimSpace(msg.Message.GetPushName()); pushName != "" {
							canonStr := normalizeNonADJIDString(canonicalPartJID)
							if canonStr == "" && sender != "" && !strings.Contains(sender, "@") {
								canonStr = sender + "@" + types.DefaultUserServer
							}
							if canonStr != "" {
								_ = upsertContactIdentity(convTx, canonStr, canonStr, classifyIdentityKind(canonStr), pushName)
								if rawPart != "" && rawPart != canonStr {
									_ = upsertContactIdentity(convTx, canonStr, rawPart, classifyIdentityKind(rawPart), pushName)
								}
							}
						}
					} else if isFromMe && client != nil && client.Store != nil && client.Store.ID != nil {
						sender = client.Store.ID.User
					} else {
						sender = jid.User
					}
				} else {
					sender = jid.User
				}

				// Store message
				msgID := ""
				if msg.Message.Key != nil && msg.Message.Key.ID != nil {
					msgID = *msg.Message.Key.ID
				}

				// Get message timestamp
				timestamp := time.Time{}
				if ts := msg.Message.GetMessageTimestamp(); ts != 0 {
					timestamp = time.Unix(int64(ts), 0).UTC()
				} else {
					timestamp = time.Now().UTC()
				}

				err = storeMessageTx(
					convTx,
					msgID,
					chatJID,
					sender,
					content,
					timestamp,
					isFromMe,
					mediaType,
					filename,
					url,
					mediaKey,
					fileSHA256,
					fileEncSHA256,
					fileLength,
					semantics,
					false,
				)
				if err != nil {
					logger.Warnf("Failed to store history message: %v", err)
					storeHealth.failed(messageStore, err)
				} else {
					storeMessageDirectPath(convTx, msgID, chatJID, extractMediaDirectPath(msg.Message.GetMessage()))
					convSynced++
				}
			}
			if commitErr := convTx.Commit(); commitErr != nil {
				_ = convTx.Rollback()
				logger.Warnf("Failed to commit history conversation batch: %v", commitErr)
				storeHealth.failed(messageStore, commitErr)
			} else {
				syncedCount += convSynced
			}
		}
	}

	fmt.Printf("History sync complete. Stored %d messages.\n", syncedCount)
}

// Request history sync from the server
func requestHistorySync(client *whatsmeow.Client) {
	if client == nil {
		fmt.Println("Client is not initialized. Cannot request history sync.")
		return
	}

	if !client.IsConnected() {
		fmt.Println("Client is not connected. Please ensure you are connected to WhatsApp first.")
		return
	}

	if client.Store.ID == nil {
		fmt.Println("Client is not logged in. Please scan the QR code first.")
		return
	}

	// Build and send a history sync request
	historyMsg := client.BuildHistorySyncRequest(nil, 100)
	if historyMsg == nil {
		fmt.Println("Failed to build history sync request.")
		return
	}

	_, err := client.SendMessage(context.Background(), types.JID{
		Server: "s.whatsapp.net",
		User:   "status",
	}, historyMsg)

	if err != nil {
		fmt.Printf("Failed to request history sync: %v\n", err)
	} else {
		fmt.Println("History sync requested. Waiting for server response...")
	}
}

// analyzeOggOpus tries to extract duration and generate a simple waveform from an Ogg Opus file
func analyzeOggOpus(data []byte) (duration uint32, waveform []byte, err error) {
	// Try to detect if this is a valid Ogg file by checking for the "OggS" signature
	// at the beginning of the file
	if len(data) < 4 || string(data[0:4]) != "OggS" {
		return 0, nil, fmt.Errorf("not a valid Ogg file (missing OggS signature)")
	}

	// Parse Ogg pages to find the last page with a valid granule position
	var lastGranule uint64
	var sampleRate uint32 = 48000 // Default Opus sample rate
	var preSkip uint16 = 0
	var foundOpusHead bool

	// Scan through the file looking for Ogg pages
	for i := 0; i < len(data); {
		// Check if we have enough data to read Ogg page header
		if i+27 >= len(data) {
			break
		}

		// Verify Ogg page signature
		if string(data[i:i+4]) != "OggS" {
			// Skip until next potential page
			i++
			continue
		}

		// Extract header fields
		granulePos := binary.LittleEndian.Uint64(data[i+6 : i+14])
		pageSeqNum := binary.LittleEndian.Uint32(data[i+18 : i+22])
		numSegments := int(data[i+26])

		// Extract segment table
		if i+27+numSegments >= len(data) {
			break
		}
		segmentTable := data[i+27 : i+27+numSegments]

		// Calculate page size
		pageSize := 27 + numSegments
		for _, segLen := range segmentTable {
			pageSize += int(segLen)
		}

		// Check if we're looking at an OpusHead packet (should be in first few pages)
		if !foundOpusHead && pageSeqNum <= 1 {
			if i+pageSize > len(data) {
				break
			}
			// Look for "OpusHead" marker in this page
			pageData := data[i : i+pageSize]
			headPos := bytes.Index(pageData, []byte("OpusHead"))
			if headPos >= 0 {
				// Found OpusHead, extract sample rate and pre-skip
				// OpusHead format: Magic(8) + Version(1) + Channels(1) + PreSkip(2) + SampleRate(4) + ...
				headPos += 8 // Skip "OpusHead" marker
				if headPos+16 <= len(pageData) {
					preSkip = binary.LittleEndian.Uint16(pageData[headPos+10 : headPos+12])
					parsedRate := binary.LittleEndian.Uint32(pageData[headPos+12 : headPos+16])
					if parsedRate > 0 {
						sampleRate = parsedRate
					}
					foundOpusHead = true
					fmt.Printf("Found OpusHead: sampleRate=%d, preSkip=%d\n", sampleRate, preSkip)
				}
			}
		}

		// Keep track of last valid granule position
		if granulePos != 0 {
			lastGranule = granulePos
		}

		// Move to next page
		i += pageSize
	}

	if !foundOpusHead {
		fmt.Println("Warning: OpusHead not found, using default values")
	}

	// Calculate duration based on granule position
	if lastGranule > uint64(preSkip) && sampleRate > 0 {
		// Formula for duration: (lastGranule - preSkip) / sampleRate
		durationSeconds := float64(lastGranule-uint64(preSkip)) / float64(sampleRate)
		duration = uint32(math.Ceil(durationSeconds))
		fmt.Printf("Calculated Opus duration from granule: %f seconds (lastGranule=%d)\n",
			durationSeconds, lastGranule)
	} else {
		// Fallback to rough estimation if granule position not found
		fmt.Println("Warning: No valid granule position found, using estimation")
		durationEstimate := float64(len(data)) / 2000.0 // Very rough approximation
		duration = uint32(durationEstimate)
	}

	// Make sure we have a reasonable duration (at least 1 second, at most 300 seconds)
	if duration < 1 {
		duration = 1
	} else if duration > 300 {
		duration = 300
	}

	// Generate waveform
	waveform = placeholderWaveform(duration)

	fmt.Printf("Ogg Opus analysis: size=%d bytes, calculated duration=%d sec, waveform=%d bytes\n",
		len(data), duration, len(waveform))

	return duration, waveform, nil
}

// min returns the smaller of x or y
func min(x, y int) int {
	if x < y {
		return x
	}
	return y
}

// placeholderWaveform generates a synthetic waveform for WhatsApp voice messages
// that appears natural with some variability based on the duration
func placeholderWaveform(duration uint32) []byte {
	// WhatsApp expects a 64-byte waveform for voice messages
	const waveformLength = 64
	waveform := make([]byte, waveformLength)

	// Seed the random number generator for consistent results with the same duration
	rand.Seed(int64(duration))

	// Create a more natural looking waveform with some patterns and variability
	// rather than completely random values

	// Base amplitude and frequency - longer messages get faster frequency
	baseAmplitude := 35.0
	frequencyFactor := float64(min(int(duration), 120)) / 30.0

	for i := range waveform {
		// Position in the waveform (normalized 0-1)
		pos := float64(i) / float64(waveformLength)

		// Create a wave pattern with some randomness
		// Use multiple sine waves of different frequencies for more natural look
		val := baseAmplitude * math.Sin(pos*math.Pi*frequencyFactor*8)
		val += (baseAmplitude / 2) * math.Sin(pos*math.Pi*frequencyFactor*16)

		// Add some randomness to make it look more natural
		val += (rand.Float64() - 0.5) * 15

		// Add some fade-in and fade-out effects
		fadeInOut := math.Sin(pos * math.Pi)
		val = val * (0.7 + 0.3*fadeInOut)

		// Center around 50 (typical voice baseline)
		val = val + 50

		// Ensure values stay within WhatsApp's expected range (0-100)
		if val < 0 {
			val = 0
		} else if val > 100 {
			val = 100
		}

		waveform[i] = byte(val)
	}

	return waveform
}
