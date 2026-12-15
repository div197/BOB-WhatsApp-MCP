package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"runtime/debug"
	"strconv"
	"strings"
	"sync"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/appstate"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"go.mau.fi/whatsmeow/proto/waMmsRetry"
	"go.mau.fi/whatsmeow/proto/waSyncAction"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

// agentEventFrame carries bounded metadata over SSE without message bodies or secrets.
type agentEventFrame struct {
	Sequence   int64  `json:"sequence,omitempty"`
	Kind       string `json:"event_kind"`
	MessageID  string `json:"message_id"`
	ChatJID    string `json:"chat_jid"`
	ActorJID   string `json:"actor_jid,omitempty"`
	OccurredAt string `json:"occurred_at"`
}

type eventBroker struct {
	mu          sync.RWMutex
	subscribers map[chan agentEventFrame]struct{}
}

func newEventBroker() *eventBroker {
	return &eventBroker{
		subscribers: make(map[chan agentEventFrame]struct{}),
	}
}

func (b *eventBroker) Subscribe() (<-chan agentEventFrame, func()) {
	ch := make(chan agentEventFrame, 64)
	b.mu.Lock()
	b.subscribers[ch] = struct{}{}
	b.mu.Unlock()
	unsubscribe := func() {
		b.mu.Lock()
		if _, ok := b.subscribers[ch]; ok {
			delete(b.subscribers, ch)
			close(ch)
		}
		b.mu.Unlock()
	}
	return ch, unsubscribe
}

func (b *eventBroker) Publish(frame agentEventFrame) {
	if b == nil {
		return
	}
	b.mu.RLock()
	defer b.mu.RUnlock()
	for ch := range b.subscribers {
		select {
		case ch <- frame:
		default:
			// Drop frames for stalled consumers rather than blocking live WhatsApp ingestion.
		}
	}
}

func (store *MessageStore) publishAgentEvent(kind, messageID, chatJID, actorJID string, occurredAt time.Time) {
	store.publishAgentEventWithSeq(kind, messageID, chatJID, actorJID, occurredAt, 0)
}

func (store *MessageStore) publishAgentEventWithSeq(kind, messageID, chatJID, actorJID string, occurredAt time.Time, seq int64) {
	if store == nil || store.events == nil {
		return
	}
	if occurredAt.IsZero() {
		occurredAt = time.Now().UTC()
	}
	store.events.Publish(agentEventFrame{
		Sequence:   seq,
		Kind:       kind,
		MessageID:  messageID,
		ChatJID:    chatJID,
		ActorJID:   actorJID,
		OccurredAt: occurredAt.UTC().Format(time.RFC3339Nano),
	})
}

func ensureExtensionSchema(db *sql.DB) error {
	if err := ensureSQLiteColumn(db, "messages", "direct_path", "TEXT NOT NULL DEFAULT ''"); err != nil {
		return fmt.Errorf("failed to add messages.direct_path: %v", err)
	}
	_, err := db.Exec(`
		CREATE TABLE IF NOT EXISTS media_retry_requests (
			message_id TEXT NOT NULL,
			chat_jid TEXT NOT NULL,
			status TEXT NOT NULL CHECK(status IN ('pending','recovered','failed')),
			error_code TEXT NOT NULL DEFAULT '',
			direct_path TEXT NOT NULL DEFAULT '',
			updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
			PRIMARY KEY (message_id, chat_jid)
		);

		CREATE TABLE IF NOT EXISTS contact_identities (
			canonical_jid TEXT NOT NULL,
			alias_jid TEXT NOT NULL,
			identity_kind TEXT NOT NULL CHECK(identity_kind IN ('pn','lid','bsuid','username','other')),
			display_label TEXT NOT NULL DEFAULT '',
			updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
			PRIMARY KEY (canonical_jid, alias_jid)
		);

		CREATE INDEX IF NOT EXISTS idx_contact_identities_alias
			ON contact_identities(alias_jid);
	`)
	return err
}

func classifyIdentityKind(identifier string) string {
	lower := strings.ToLower(strings.TrimSpace(identifier))
	switch {
	case strings.HasSuffix(lower, "@"+types.DefaultUserServer):
		return "pn"
	case strings.HasSuffix(lower, "@"+types.HiddenUserServer):
		return "lid"
	case strings.HasSuffix(lower, "@bsuid") || strings.HasPrefix(lower, "bsuid:"):
		return "bsuid"
	case strings.HasPrefix(lower, "@") || strings.HasSuffix(lower, "@username"):
		return "username"
	default:
		return "other"
	}
}

func normalizeNonADJIDString(jid types.JID) string {
	if jid.IsEmpty() {
		return ""
	}
	return jid.ToNonAD().String()
}

type sqlExecutor interface {
	Exec(query string, args ...interface{}) (sql.Result, error)
}

func upsertContactIdentity(exec sqlExecutor, canonicalJID, aliasJID, kind, label string) error {
	if exec == nil {
		return nil
	}
	canonical := strings.TrimSpace(canonicalJID)
	alias := strings.TrimSpace(aliasJID)
	if canonical == "" || alias == "" {
		return nil
	}
	if strings.TrimSpace(kind) == "" {
		kind = classifyIdentityKind(alias)
	}
	_, err := exec.Exec(
		`INSERT INTO contact_identities(canonical_jid, alias_jid, identity_kind, display_label, updated_at)
		 VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
		 ON CONFLICT(canonical_jid, alias_jid) DO UPDATE SET
		   identity_kind = excluded.identity_kind,
		   display_label = CASE WHEN excluded.display_label <> '' THEN excluded.display_label ELSE contact_identities.display_label END,
		   updated_at = CURRENT_TIMESTAMP`,
		canonical, alias, kind, strings.TrimSpace(label),
	)
	return err
}

func (store *MessageStore) upsertContactIdentity(canonicalJID, aliasJID, kind, label string) error {
	if store == nil || store.db == nil {
		return nil
	}
	return upsertContactIdentity(store.db, canonicalJID, aliasJID, kind, label)
}

func (store *MessageStore) recordMessageSourceIdentities(
	isGroup, isFromMe bool,
	canonicalChat, canonicalSender, rawChat, rawSender, rawSenderAlt, rawRecipientAlt types.JID,
	pushName string,
) {
	if store == nil || store.db == nil {
		return
	}
	label := ""
	if !isFromMe && !isGroup {
		label = strings.TrimSpace(pushName)
	}
	if !isGroup && !canonicalChat.IsEmpty() && canonicalChat.Server != types.BroadcastServer && canonicalChat.Server != types.NewsletterServer {
		canon := normalizeNonADJIDString(canonicalChat)
		_ = store.upsertContactIdentity(canon, canon, classifyIdentityKind(canon), label)
		for _, candidate := range []types.JID{rawChat, rawSender, rawSenderAlt, rawRecipientAlt} {
			if candidate.IsEmpty() || candidate.Server == types.BroadcastServer || candidate.Server == types.NewsletterServer {
				continue
			}
			alias := normalizeNonADJIDString(candidate)
			if alias != "" {
				_ = store.upsertContactIdentity(canon, alias, classifyIdentityKind(alias), label)
			}
		}
		return
	}
	if !canonicalSender.IsEmpty() && canonicalSender.Server != types.BroadcastServer {
		canonSender := normalizeNonADJIDString(canonicalSender)
		_ = store.upsertContactIdentity(canonSender, canonSender, classifyIdentityKind(canonSender), "")
		if !rawSender.IsEmpty() {
			alias := normalizeNonADJIDString(rawSender)
			_ = store.upsertContactIdentity(canonSender, alias, classifyIdentityKind(alias), "")
		}
		if !rawSenderAlt.IsEmpty() {
			alias := normalizeNonADJIDString(rawSenderAlt)
			_ = store.upsertContactIdentity(canonSender, alias, classifyIdentityKind(alias), "")
		}
	}
}

func resolveContactIdentities(db *sql.DB, identifier string) (map[string]interface{}, error) {
	query := strings.TrimSpace(identifier)
	if query == "" {
		return nil, errors.New("identifier is required")
	}
	digits := make([]rune, 0, len(query))
	for _, r := range query {
		if r >= '0' && r <= '9' {
			digits = append(digits, r)
		}
	}
	digitStr := string(digits)
	candidates := []string{query}
	if digitStr != "" && !strings.Contains(query, "@") {
		candidates = append(candidates, digitStr+"@s.whatsapp.net", digitStr+"@lid")
	}

	canonicalJID := ""
	for _, candidate := range candidates {
		err := db.QueryRow(
			`SELECT canonical_jid FROM contact_identities WHERE canonical_jid = ? OR alias_jid = ? LIMIT 1`,
			candidate, candidate,
		).Scan(&canonicalJID)
		if err == nil && canonicalJID != "" {
			break
		}
	}
	if canonicalJID == "" {
		lowerQuery := strings.ToLower(query)
		if strings.HasPrefix(lowerQuery, "@") {
			_ = db.QueryRow(
				`SELECT canonical_jid FROM contact_identities WHERE LOWER(alias_jid) = ? OR LOWER(alias_jid) = ? OR LOWER(display_label) = ? LIMIT 1`,
				lowerQuery, strings.TrimPrefix(lowerQuery, "@")+"@username", lowerQuery,
			).Scan(&canonicalJID)
		}
	}
	if canonicalJID == "" {
		likeDigit := ""
		if digitStr != "" {
			likeDigit = "%" + digitStr + "%"
		} else {
			likeDigit = "%" + query + "%"
		}
		_ = db.QueryRow(
			`SELECT jid FROM chats WHERE jid = ? OR jid LIKE ? OR LOWER(COALESCE(name, '')) LIKE LOWER(?) ORDER BY CASE WHEN jid LIKE '%@s.whatsapp.net' THEN 0 ELSE 1 END, COALESCE(last_message_time, '') DESC LIMIT 1`,
			query, likeDigit, "%"+query+"%",
		).Scan(&canonicalJID)
	}

	aliases := make([]map[string]interface{}, 0)
	if canonicalJID != "" {
		rows, err := db.Query(
			`SELECT alias_jid, identity_kind, COALESCE(display_label, ''), COALESCE(updated_at, '')
			 FROM contact_identities WHERE canonical_jid = ?
			 ORDER BY CASE identity_kind WHEN 'pn' THEN 0 WHEN 'username' THEN 1 WHEN 'bsuid' THEN 2 WHEN 'lid' THEN 3 ELSE 4 END, alias_jid ASC`,
			canonicalJID,
		)
		if err == nil {
			defer rows.Close()
			for rows.Next() {
				var aliasJID, kind, label, updatedAt string
				if scanErr := rows.Scan(&aliasJID, &kind, &label, &updatedAt); scanErr == nil {
					aliases = append(aliases, map[string]interface{}{
						"alias_jid":     aliasJID,
						"identity_kind": kind,
						"display_label": label,
						"updated_at":    updatedAt,
					})
				}
			}
		}
	}

	var chat map[string]interface{}
	if canonicalJID != "" {
		var jid, name, lastTime string
		if err := db.QueryRow(
			`SELECT jid, COALESCE(name, ''), COALESCE(last_message_time, '') FROM chats WHERE jid = ? LIMIT 1`,
			canonicalJID,
		).Scan(&jid, &name, &lastTime); err == nil {
			chat = map[string]interface{}{
				"jid":               jid,
				"name":              name,
				"last_message_time": lastTime,
			}
		}
	}

	return map[string]interface{}{
		"success":       true,
		"query":         query,
		"resolved":      canonicalJID != "",
		"canonical_jid": canonicalJID,
		"aliases":       aliases,
		"chat":          chat,
	}, nil
}

func whatsmeowProtocolHealth(store *MessageStore) map[string]interface{} {
	whatsmeowVersion := "unknown"
	goVersion := "unknown"
	if info, ok := debug.ReadBuildInfo(); ok && info != nil {
		if info.GoVersion != "" {
			goVersion = info.GoVersion
		}
		for _, dep := range info.Deps {
			if dep != nil && dep.Path == "go.mau.fi/whatsmeow" {
				whatsmeowVersion = dep.Version
				if dep.Replace != nil && dep.Replace.Version != "" {
					whatsmeowVersion = dep.Replace.Version
				}
				break
			}
		}
	}

	warnings := make([]string, 0)
	eventsOut := make([]map[string]interface{}, 0)
	needsUpgrade := false
	if store != nil && store.db != nil {
		rows, err := store.db.Query(
			`SELECT event_type, COALESCE(detail, ''), COALESCE(occurred_at, '')
			 FROM bridge_events
			 WHERE event_type IN ('client_outdated', 'temporary_ban', 'stream_replaced', 'logged_out', 'connect_failure')
			 ORDER BY id DESC LIMIT 10`,
		)
		if err == nil {
			defer rows.Close()
			seen := make(map[string]bool)
			for rows.Next() {
				var evType, detail, occurredAt string
				if scanErr := rows.Scan(&evType, &detail, &occurredAt); scanErr == nil {
					eventsOut = append(eventsOut, map[string]interface{}{
						"event_type":  evType,
						"detail":      detail,
						"occurred_at": occurredAt,
					})
					if !seen[evType] {
						seen[evType] = true
						switch evType {
						case "client_outdated":
							needsUpgrade = true
							warnings = append(warnings, "WhatsApp flagged this whatsmeow build as outdated; update go.mau.fi/whatsmeow and rebuild the bridge.")
						case "temporary_ban":
							warnings = append(warnings, "Recent temporary ban recorded by WhatsApp Web; pause outbound bursts and inspect rate limits.")
						case "stream_replaced":
							warnings = append(warnings, "Session stream was replaced by another bridge process; ensure only a single daemon owns this store directory.")
						case "logged_out":
							warnings = append(warnings, "WhatsApp device session logged out; re-pair via bob-whatsapp pair.")
						}
					}
				}
			}
		}
	}

	return map[string]interface{}{
		"bridge_version":         bridgeVersion,
		"whatsmeow_version":      whatsmeowVersion,
		"go_version":             goVersion,
		"needs_upgrade":          needsUpgrade,
		"warnings":               warnings,
		"recent_critical_events": eventsOut,
	}
}

func (store *MessageStore) recordMediaRetryState(messageID, chatJID, status, errorCode, directPath string) error {
	if strings.TrimSpace(messageID) == "" || strings.TrimSpace(chatJID) == "" {
		return errors.New("message ID and chat JID are required")
	}
	_, err := store.db.Exec(
		`INSERT INTO media_retry_requests(message_id, chat_jid, status, error_code, direct_path, updated_at)
		 VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
		 ON CONFLICT(message_id, chat_jid) DO UPDATE SET
		   status = excluded.status,
		   error_code = excluded.error_code,
		   direct_path = CASE WHEN excluded.direct_path <> '' THEN excluded.direct_path ELSE media_retry_requests.direct_path END,
		   updated_at = CURRENT_TIMESTAMP`,
		messageID, chatJID, status, errorCode, directPath,
	)
	return err
}

func (store *MessageStore) applyMediaRetryDirectPath(messageID, chatJID, directPath string) error {
	if strings.TrimSpace(directPath) == "" {
		return store.recordMediaRetryState(messageID, chatJID, "failed", "media_retry_empty_path", "")
	}
	tx, err := store.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err := tx.Exec(
		`UPDATE messages SET direct_path = ?,
		 url = CASE WHEN url = '' THEN ? ELSE url END
		 WHERE id = ? AND chat_jid = ?`,
		directPath, "https://mmg.whatsapp.net"+directPath, messageID, chatJID,
	); err != nil {
		return err
	}
	if _, err := tx.Exec(
		`INSERT INTO media_retry_requests(message_id, chat_jid, status, error_code, direct_path, updated_at)
		 VALUES (?, ?, 'recovered', '', ?, CURRENT_TIMESTAMP)
		 ON CONFLICT(message_id, chat_jid) DO UPDATE SET
		   status = 'recovered',
		   error_code = '',
		   direct_path = excluded.direct_path,
		   updated_at = CURRENT_TIMESTAMP`,
		messageID, chatJID, directPath,
	); err != nil {
		return err
	}
	return tx.Commit()
}

func (store *MessageStore) getMediaRetryStatus(messageID, chatJID string) (map[string]interface{}, error) {
	var status, errorCode, directPath, updatedAt string
	err := store.db.QueryRow(
		`SELECT status, COALESCE(error_code,''), COALESCE(direct_path,''), COALESCE(updated_at,'')
		 FROM media_retry_requests WHERE message_id = ? AND chat_jid = ?`,
		messageID, chatJID,
	).Scan(&status, &errorCode, &directPath, &updatedAt)
	if err == sql.ErrNoRows {
		return map[string]interface{}{
			"success":    true,
			"message_id": messageID,
			"chat_jid":   chatJID,
			"status":     "none",
		}, nil
	}
	if err != nil {
		return nil, err
	}
	return map[string]interface{}{
		"success":           true,
		"message_id":        messageID,
		"chat_jid":          chatJID,
		"status":            status,
		"error_code":        errorCode,
		"direct_path_ready": directPath != "",
		"updated_at":        updatedAt,
	}, nil
}

func handleMediaRetryEvent(messageStore *MessageStore, evt *events.MediaRetry, logger waLog.Logger) {
	if messageStore == nil || evt == nil {
		return
	}
	chatJID := evt.ChatID.String()
	_, _, _, mediaKey, _, _, _, err := messageStore.GetMediaInfo(string(evt.MessageID), chatJID)
	if err != nil || len(mediaKey) == 0 {
		_ = messageStore.recordMediaRetryState(string(evt.MessageID), chatJID, "failed", "media_key_missing", "")
		return
	}
	retryData, decErr := whatsmeow.DecryptMediaRetryNotification(evt, mediaKey)
	if decErr != nil {
		logger.Warnf("Media retry failed for %s: %v", evt.MessageID, decErr)
		_ = messageStore.recordMediaRetryState(string(evt.MessageID), chatJID, "failed", "media_retry_rejected", "")
		return
	}
	if retryData.GetResult() != waMmsRetry.MediaRetryNotification_SUCCESS {
		_ = messageStore.recordMediaRetryState(string(evt.MessageID), chatJID, "failed", strings.ToLower(retryData.GetResult().String()), "")
		return
	}
	if err := messageStore.applyMediaRetryDirectPath(string(evt.MessageID), chatJID, retryData.GetDirectPath()); err != nil {
		logger.Warnf("Failed to save recovered media path: %v", err)
		return
	}
	_ = messageStore.recordBridgeEvent("media_retry_recovered", chatJID+"|"+string(evt.MessageID))
}

func (store *MessageStore) markMessageDeletedLocal(messageID, chatJID string, deletedAt time.Time) error {
	if deletedAt.IsZero() {
		deletedAt = time.Now().UTC()
	}
	_, err := store.db.Exec(
		`UPDATE messages SET deleted_at = COALESCE(deleted_at, ?) WHERE id = ? AND chat_jid = ?`,
		deletedAt, messageID, chatJID,
	)
	return err
}

func buildDeleteForMePatch(chatJID, senderJID types.JID, messageID string, fromMe, deleteMedia bool, msgTime time.Time) appstate.PatchInfo {
	fromMeBit := "0"
	if fromMe {
		fromMeBit = "1"
	}
	participant := "0"
	if !fromMe && !senderJID.IsEmpty() && chatJID.User != senderJID.User {
		participant = senderJID.ToNonAD().String()
	}
	ts := msgTime.Unix()
	if msgTime.IsZero() {
		ts = time.Now().Unix()
	}
	return appstate.PatchInfo{
		Type: appstate.WAPatchRegularHigh,
		Mutations: []appstate.MutationInfo{{
			Index:   []string{appstate.IndexDeleteMessageForMe, chatJID.String(), messageID, fromMeBit, participant},
			Version: 3,
			Value: &waSyncAction.SyncActionValue{
				DeleteMessageForMeAction: &waSyncAction.DeleteMessageForMeAction{
					DeleteMedia:      proto.Bool(deleteMedia),
					MessageTimestamp: proto.Int64(ts),
				},
			},
		}},
	}
}

type DeleteForMeRequest struct {
	ChatJID        string `json:"chat_jid"`
	MessageID      string `json:"message_id"`
	DeleteMedia    bool   `json:"delete_media,omitempty"`
	IdempotencyKey string `json:"idempotency_key"`
}

func validateDeleteForMeRequest(req DeleteForMeRequest) error {
	if _, err := parseRequiredJID(req.ChatJID, "chat"); err != nil {
		return err
	}
	if strings.TrimSpace(req.MessageID) == "" || strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("message ID and idempotency key are required")
	}
	return nil
}

type MediaRetryRequest struct {
	ChatJID        string `json:"chat_jid"`
	MessageID      string `json:"message_id"`
	IdempotencyKey string `json:"idempotency_key"`
}

func validateMediaRetryRequest(req MediaRetryRequest) error {
	if _, err := parseRequiredJID(req.ChatJID, "chat"); err != nil {
		return err
	}
	if strings.TrimSpace(req.MessageID) == "" || strings.TrimSpace(req.IdempotencyKey) == "" {
		return errors.New("message ID and idempotency key are required")
	}
	return nil
}

func extractEventMessageSemantics(evt *waProto.EventMessage) MessageSemantics {
	if evt == nil {
		return MessageSemantics{}
	}
	payload := map[string]interface{}{
		"name":                 evt.GetName(),
		"description":          evt.GetDescription(),
		"start_time":           evt.GetStartTime(),
		"end_time":             evt.GetEndTime(),
		"is_canceled":          evt.GetIsCanceled(),
		"extra_guests_allowed": evt.GetExtraGuestsAllowed(),
		"is_schedule_call":     evt.GetIsScheduleCall(),
		"join_link":            evt.GetJoinLink(),
	}
	if loc := evt.GetLocation(); loc != nil {
		payload["location"] = map[string]interface{}{
			"latitude":  loc.GetDegreesLatitude(),
			"longitude": loc.GetDegreesLongitude(),
			"name":      loc.GetName(),
			"address":   loc.GetAddress(),
		}
	}
	return MessageSemantics{
		Kind:        "event",
		SearchText:  strings.TrimSpace(evt.GetName() + " " + evt.GetDescription()),
		PayloadJSON: mustJSON(payload),
	}
}

func buildForwardedMediaMessage(ctx context.Context, client *whatsmeow.Client, messageStore *MessageStore, sourceChatJID, sourceMessageID, caption string) (*waProto.Message, error) {
	success, mediaType, filename, filePath, err := downloadMedia(ctx, client, messageStore, sourceMessageID, sourceChatJID)
	if err != nil || !success {
		return nil, fmt.Errorf("source media unavailable in governed store: %v", err)
	}
	mediaBytes, err := os.ReadFile(filePath)
	if err != nil {
		return nil, fmt.Errorf("failed to read governed media: %w", err)
	}
	var waMedia whatsmeow.MediaType
	var mime string
	switch mediaType {
	case "image":
		waMedia, mime = whatsmeow.MediaImage, "image/jpeg"
	case "video":
		waMedia, mime = whatsmeow.MediaVideo, "video/mp4"
	case "audio":
		waMedia, mime = whatsmeow.MediaAudio, "audio/ogg; codecs=opus"
	case "document":
		waMedia, mime = whatsmeow.MediaDocument, "application/octet-stream"
	case "sticker":
		waMedia, mime = whatsmeow.MediaImage, "image/webp"
	default:
		return nil, fmt.Errorf("unsupported media type for forward: %s", mediaType)
	}
	upload, err := client.Upload(ctx, mediaBytes, waMedia)
	if err != nil {
		return nil, err
	}
	fwdCtx := &waProto.ContextInfo{IsForwarded: proto.Bool(true), ForwardingScore: proto.Uint32(1)}
	switch mediaType {
	case "image":
		return &waProto.Message{ImageMessage: &waProto.ImageMessage{
			Caption: proto.String(caption), Mimetype: proto.String(mime), URL: &upload.URL,
			DirectPath: &upload.DirectPath, MediaKey: upload.MediaKey, FileEncSHA256: upload.FileEncSHA256,
			FileSHA256: upload.FileSHA256, FileLength: &upload.FileLength, ContextInfo: fwdCtx,
		}}, nil
	case "video":
		return &waProto.Message{VideoMessage: &waProto.VideoMessage{
			Caption: proto.String(caption), Mimetype: proto.String(mime), URL: &upload.URL,
			DirectPath: &upload.DirectPath, MediaKey: upload.MediaKey, FileEncSHA256: upload.FileEncSHA256,
			FileSHA256: upload.FileSHA256, FileLength: &upload.FileLength, ContextInfo: fwdCtx,
		}}, nil
	case "audio":
		return &waProto.Message{AudioMessage: &waProto.AudioMessage{
			Mimetype: proto.String(mime), URL: &upload.URL, DirectPath: &upload.DirectPath,
			MediaKey: upload.MediaKey, FileEncSHA256: upload.FileEncSHA256, FileSHA256: upload.FileSHA256,
			FileLength: &upload.FileLength, ContextInfo: fwdCtx,
		}}, nil
	case "sticker":
		return &waProto.Message{StickerMessage: &waProto.StickerMessage{
			Mimetype: proto.String(mime), URL: &upload.URL, DirectPath: &upload.DirectPath,
			MediaKey: upload.MediaKey, FileEncSHA256: upload.FileEncSHA256, FileSHA256: upload.FileSHA256,
			FileLength: &upload.FileLength, ContextInfo: fwdCtx,
		}}, nil
	default:
		return &waProto.Message{DocumentMessage: &waProto.DocumentMessage{
			Title: proto.String(filename), FileName: proto.String(filename), Caption: proto.String(caption),
			Mimetype: proto.String(mime), URL: &upload.URL, DirectPath: &upload.DirectPath,
			MediaKey: upload.MediaKey, FileEncSHA256: upload.FileEncSHA256, FileSHA256: upload.FileSHA256,
			FileLength: &upload.FileLength, ContextInfo: fwdCtx,
		}}, nil
	}
}

func registerExtensionRoutes(mux *http.ServeMux, client *whatsmeow.Client, messageStore *MessageStore, logger waLog.Logger) {
	// Token-authenticated metadata-only live event stream (zero message content).
	mux.HandleFunc("/api/events/stream", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		if messageStore == nil || messageStore.events == nil {
			http.Error(w, "Event stream unavailable", http.StatusServiceUnavailable)
			return
		}
		flusher, ok := w.(http.Flusher)
		if !ok {
			http.Error(w, "Streaming unsupported", http.StatusInternalServerError)
			return
		}
		_ = http.NewResponseController(w).SetWriteDeadline(time.Time{})
		w.Header().Set("Content-Type", "text/event-stream")
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Connection", "keep-alive")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(": connected\n\n"))
		flusher.Flush()

		writeSSEFrame := func(frame agentEventFrame) bool {
			encoded, err := json.Marshal(frame)
			if err != nil {
				return true
			}
			if frame.Sequence > 0 {
				if _, err := fmt.Fprintf(w, "id: %d\n", frame.Sequence); err != nil {
					return false
				}
			}
			if _, err := fmt.Fprintf(w, "event: %s\ndata: %s\n\n", frame.Kind, encoded); err != nil {
				return false
			}
			flusher.Flush()
			return true
		}

		// Subscribe before replaying persisted agent_events so concurrent commits aren't missed.
		sub, unsubscribe := messageStore.events.Subscribe()
		defer unsubscribe()

		var lastSentSeq int64
		rawLastEventID := strings.TrimSpace(r.Header.Get("Last-Event-ID"))
		if rawLastEventID == "" {
			rawLastEventID = strings.TrimSpace(r.URL.Query().Get("last_event_id"))
		}
		if rawLastEventID != "" && messageStore.db != nil {
			if sinceSeq, parseErr := strconv.ParseInt(rawLastEventID, 10, 64); parseErr == nil && sinceSeq >= 0 {
				replayRows, queryErr := messageStore.db.Query(
					`SELECT sequence, event_kind, COALESCE(message_id, ''), COALESCE(chat_jid, ''), COALESCE(actor_jid, ''), occurred_at
					 FROM agent_events
					 WHERE sequence > ?
					 ORDER BY sequence ASC
					 LIMIT 200`,
					sinceSeq,
				)
				if queryErr == nil {
					var replayFrames []agentEventFrame
					for replayRows.Next() {
						var seq int64
						var kind, msgID, cJID, aJID string
						var tsRaw interface{}
						if replayRows.Scan(&seq, &kind, &msgID, &cJID, &aJID, &tsRaw) == nil {
							replayFrames = append(replayFrames, agentEventFrame{
								Sequence:   seq,
								Kind:       kind,
								MessageID:  msgID,
								ChatJID:    cJID,
								ActorJID:   aJID,
								OccurredAt: formatDBTimestamp(tsRaw),
							})
						}
					}
					replayRows.Close()
					for _, frame := range replayFrames {
						if !writeSSEFrame(frame) {
							return
						}
						if frame.Sequence > lastSentSeq {
							lastSentSeq = frame.Sequence
						}
					}
				}
			}
		}

		ticker := time.NewTicker(25 * time.Second)
		defer ticker.Stop()

		for {
			select {
			case <-r.Context().Done():
				return
			case frame, open := <-sub:
				if !open {
					return
				}
				if frame.Sequence > 0 && frame.Sequence <= lastSentSeq {
					continue
				}
				if frame.Sequence > lastSentSeq {
					lastSentSeq = frame.Sequence
				}
				if !writeSSEFrame(frame) {
					return
				}
			case <-ticker.C:
				if _, err := w.Write([]byte(": keepalive\n\n")); err != nil {
					return
				}
				flusher.Flush()
			}
		}
	})

	// Asynchronous 404/410 expired media re-upload request from phone.
	mux.HandleFunc("/api/media/retry", func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodGet {
			messageID := strings.TrimSpace(r.URL.Query().Get("message_id"))
			chatJID := strings.TrimSpace(r.URL.Query().Get("chat_jid"))
			if messageID == "" || chatJID == "" {
				http.Error(w, "message_id and chat_jid are required", http.StatusBadRequest)
				return
			}
			result, err := messageStore.getMediaRetryStatus(messageID, chatJID)
			if err != nil {
				http.Error(w, "Failed to read media retry status", http.StatusInternalServerError)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			json.NewEncoder(w).Encode(result)
			return
		}
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req MediaRetryRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateMediaRetryRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		operation := bridgeOperationFingerprint("media_retry", req.ChatJID, req.MessageID)
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, req.MessageID)
			return
		}
		chatJID, _ := parseRequiredJID(req.ChatJID, "chat")
		senderRaw, _, fromMe, deleted, err := messageStore.messageIdentity(req.MessageID, req.ChatJID)
		if err != nil || deleted {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", "Target media message is unavailable in the governed store", "")
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusNotFound)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": "Target media message not found", "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		_, _, _, mediaKey, _, _, _, mediaErr := messageStore.GetMediaInfo(req.MessageID, req.ChatJID)
		if mediaErr != nil || len(mediaKey) == 0 {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", "Message has no retryable media key", "")
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": "Message does not contain retryable media metadata", "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		senderJID := chatJID
		if parsedSender, err := parseUserJID(senderRaw, "sender"); err == nil && !parsedSender.IsEmpty() {
			senderJID = parsedSender
		}
		info := &types.MessageInfo{
			MessageSource: types.MessageSource{
				Chat:     chatJID,
				Sender:   senderJID,
				IsFromMe: fromMe,
				IsGroup:  chatJID.Server == types.GroupServer,
			},
			ID: req.MessageID,
		}
		w.Header().Set("Content-Type", "application/json")
		iqCtx, iqCancel := requestIQContext(r, iqReadTimeout())
		retryErr := client.SendMediaRetryReceipt(iqCtx, info, mediaKey)
		iqCancel()
		if retryErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", retryErr.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": fmt.Sprintf("Failed to send media retry receipt: %v", retryErr), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		_ = messageStore.recordMediaRetryState(req.MessageID, req.ChatJID, "pending", "", "")
		if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", "Media retry receipt requested", req.MessageID); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, req.MessageID)
			return
		}
		json.NewEncoder(w).Encode(map[string]interface{}{
			"success":         true,
			"message":         "Media retry receipt sent; re-check retry status or re-run download shortly",
			"delivery_status": "sent",
			"idempotency_key": req.IdempotencyKey,
			"message_id":      req.MessageID,
		})
	})

	// Delete-for-me app-state patch without revoking for remote participants.
	mux.HandleFunc("/api/message/delete-for-me", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var req DeleteForMeRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "Invalid request format", http.StatusBadRequest)
			return
		}
		if err := validateDeleteForMeRequest(req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		operation := bridgeOperationFingerprint("delete_for_me", req.ChatJID, req.MessageID, fmt.Sprintf("%t", req.DeleteMedia))
		status, prior, reserved, err := messageStore.reserveBridgeOperation(req.IdempotencyKey, operation)
		if err != nil {
			http.Error(w, err.Error(), http.StatusConflict)
			return
		}
		if !reserved {
			writeOperationReplay(w, status, prior, req.IdempotencyKey, req.MessageID)
			return
		}
		senderRaw, _, fromMe, deleted, err := messageStore.messageIdentity(req.MessageID, req.ChatJID)
		if err != nil || deleted {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", "Message unavailable for delete-for-me", "")
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusNotFound)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": "Message is unavailable in the governed store", "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		chatJID, _ := parseRequiredJID(req.ChatJID, "chat")
		senderJID, _ := parseUserJID(senderRaw, "sender")
		var msgTime time.Time
		_ = messageStore.db.QueryRow(`SELECT timestamp FROM messages WHERE id = ? AND chat_jid = ?`, req.MessageID, req.ChatJID).Scan(&msgTime)
		patch := buildDeleteForMePatch(chatJID, senderJID, req.MessageID, fromMe, req.DeleteMedia, msgTime)
		w.Header().Set("Content-Type", "application/json")
		iqCtx, iqCancel := requestIQContext(r, iqReadTimeout())
		stateErr := client.SendAppState(iqCtx, patch)
		iqCancel()
		if stateErr != nil {
			_ = messageStore.finishBridgeOperation(req.IdempotencyKey, "failed", stateErr.Error(), "")
			w.WriteHeader(http.StatusUnprocessableEntity)
			json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "message": fmt.Sprintf("Failed to sync delete-for-me: %v", stateErr), "delivery_status": "failed", "idempotency_key": req.IdempotencyKey})
			return
		}
		_ = messageStore.markMessageDeletedLocal(req.MessageID, req.ChatJID, time.Now().UTC())
		if err := messageStore.finishBridgeOperation(req.IdempotencyKey, "sent", "Message deleted locally across devices", req.MessageID); err != nil {
			writeOperationReplay(w, "pending", "", req.IdempotencyKey, req.MessageID)
			return
		}
		logger.Infof("Synced delete-for-me patch for %s", req.ChatJID)
		json.NewEncoder(w).Encode(map[string]interface{}{
			"success":         true,
			"message":         "Message deleted for your linked devices",
			"delivery_status": "sent",
			"idempotency_key": req.IdempotencyKey,
			"message_id":      req.MessageID,
		})
	})
}
