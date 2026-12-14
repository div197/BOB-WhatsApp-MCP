package main

import (
	"bufio"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/appstate"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

func TestExtensionMediaRetryAndDeleteForMe(t *testing.T) {
	storeDir := t.TempDir()
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	chat := "15550001111@s.whatsapp.net"
	msgID := "MEDIA_SYNTH_1"
	now := time.Now().UTC()
	if err := ms.StoreChat(chat, "Synthetic", now); err != nil {
		t.Fatalf("StoreChat failed: %v", err)
	}
	if err := ms.StoreMessage(msgID, chat, "15550001111", "photo", now, false, "image", "photo.jpg", "", []byte("secret-key"), []byte("sha"), []byte("enc"), 123, MessageSemantics{Kind: "image", PayloadJSON: "{}"}, true); err != nil {
		t.Fatalf("StoreMessage failed: %v", err)
	}

	status, err := ms.getMediaRetryStatus(msgID, chat)
	if err != nil || status["status"] != "none" {
		t.Fatalf("expected initial retry status 'none', got %+v (%v)", status, err)
	}
	if err := ms.recordMediaRetryState(msgID, chat, "pending", "", ""); err != nil {
		t.Fatalf("recordMediaRetryState failed: %v", err)
	}
	if err := ms.applyMediaRetryDirectPath(msgID, chat, "/v/t62/recovered.enc?ccb=1-7"); err != nil {
		t.Fatalf("applyMediaRetryDirectPath failed: %v", err)
	}
	status, err = ms.getMediaRetryStatus(msgID, chat)
	if err != nil || status["status"] != "recovered" || status["direct_path_ready"] != true {
		t.Fatalf("expected recovered status, got %+v (%v)", status, err)
	}
	var directPath, storedURL string
	if err := ms.db.QueryRow(`SELECT direct_path, url FROM messages WHERE id = ? AND chat_jid = ?`, msgID, chat).Scan(&directPath, &storedURL); err != nil {
		t.Fatalf("query recovered row failed: %v", err)
	}
	if directPath != "/v/t62/recovered.enc?ccb=1-7" || !strings.HasPrefix(storedURL, "https://mmg.whatsapp.net/v/t62/") {
		t.Fatalf("unexpected direct_path=%q url=%q", directPath, storedURL)
	}

	if err := ms.markMessageDeletedLocal(msgID, chat, now); err != nil {
		t.Fatalf("markMessageDeletedLocal failed: %v", err)
	}
	_, _, _, deleted, err := ms.messageIdentity(msgID, chat)
	if err != nil || !deleted {
		t.Fatalf("expected deleted=true after markMessageDeletedLocal, got deleted=%t err=%v", deleted, err)
	}

	groupJID, _ := types.ParseJID("123456@g.us")
	senderJID, _ := types.ParseJID("15550001111@s.whatsapp.net")
	patch := buildDeleteForMePatch(groupJID, senderJID, msgID, false, true, now)
	if patch.Type != appstate.WAPatchRegularHigh || len(patch.Mutations) != 1 {
		t.Fatalf("unexpected delete-for-me patch header: %+v", patch)
	}
	idx := patch.Mutations[0].Index
	if len(idx) != 5 || idx[0] != appstate.IndexDeleteMessageForMe || idx[2] != msgID || idx[3] != "0" || idx[4] != senderJID.String() {
		t.Fatalf("unexpected delete-for-me index: %+v", idx)
	}
}

func TestExtensionValidatorsAndEventSemantics(t *testing.T) {
	sem := extractMessageSemantics(&waProto.Message{
		EventMessage: &waProto.EventMessage{
			Name:        proto.String("Team Sync"),
			Description: proto.String("Quarterly architecture review"),
			StartTime:   proto.Int64(1790000000),
			EndTime:     proto.Int64(1790003600),
		},
	})
	if sem.Kind != "event" || !strings.Contains(sem.SearchText, "Team Sync") || !strings.Contains(sem.PayloadJSON, "1790000000") {
		t.Fatalf("unexpected EventMessage semantics: %+v", sem)
	}

	if err := validateRichMessageRequest(RichMessageRequest{
		Action:         "event",
		Recipient:      "123456@g.us",
		EventName:      "Sprint Demo",
		EventStartTime: 1790000000,
		EventEndTime:   1790003600,
		IdempotencyKey: "op-event-1",
	}); err != nil {
		t.Fatalf("valid event request rejected: %v", err)
	}
	if err := validateRichMessageRequest(RichMessageRequest{
		Action:         "event",
		Recipient:      "123456@g.us",
		EventName:      "Bad Order",
		EventStartTime: 1790003600,
		EventEndTime:   1790000000,
		IdempotencyKey: "op-event-2",
	}); err == nil {
		t.Fatalf("expected invalid end_time before start_time error")
	}

	if err := validateStatusActionRequest(StatusActionRequest{
		Action:         "post_text",
		Text:           "Synthetic status update",
		IdempotencyKey: "op-status-1",
	}); err != nil {
		t.Fatalf("valid post_text Status request rejected: %v", err)
	}
	if err := validateStatusActionRequest(StatusActionRequest{
		Action:         "post_text",
		Text:           "   ",
		IdempotencyKey: "op-status-2",
	}); err == nil {
		t.Fatalf("expected blank Status text rejection")
	}
}

func TestExtensionSSEEventStream(t *testing.T) {
	storeDir := t.TempDir()
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	container, err := sqlstore.New(t.Context(), sqliteDriverName, sqliteMemoryDSN("sse_test", true), waLog.Noop)
	if err != nil {
		t.Fatalf("sqlstore.New failed: %v", err)
	}
	defer container.Close()
	client := whatsmeow.NewClient(container.NewDevice(), waLog.Noop)

	const token = "synthetic-sse-token"
	server, _, err := startRESTServerWithToken(client, ms, 0, token)
	if err != nil {
		t.Fatalf("startRESTServerWithToken failed: %v", err)
	}
	defer server.Close()

	baseURL := "http://" + server.Addr
	unauthResp, err := http.Get(baseURL + "/api/events/stream")
	if err != nil {
		t.Fatalf("unauth SSE request failed: %v", err)
	}
	unauthResp.Body.Close()
	if unauthResp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 without token, got %d", unauthResp.StatusCode)
	}

	req, _ := http.NewRequest(http.MethodGet, baseURL+"/api/events/stream", nil)
	req.Header.Set("X-BOB-Bridge-Token", token)
	httpClient := &http.Client{Timeout: 5 * time.Second}
	resp, err := httpClient.Do(req)
	if err != nil {
		t.Fatalf("auth SSE request failed: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 SSE stream, got %d", resp.StatusCode)
	}

	scanner := bufio.NewScanner(resp.Body)
	if !scanner.Scan() || scanner.Text() != ": connected" {
		t.Fatalf("expected connected comment, got %q (err=%v)", scanner.Text(), scanner.Err())
	}

	_ = ms.StoreChat("15550002222@s.whatsapp.net", "SSE Contact", time.Now().UTC())
	_ = ms.StoreMessage("SSE_MSG_1", "15550002222@s.whatsapp.net", "15550002222", "Secret body must never leak", time.Now().UTC(), false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text", PayloadJSON: "{}"}, true)

	var eventLine, dataLine string
	for scanner.Scan() {
		line := scanner.Text()
		if line == "" {
			if dataLine != "" {
				break
			}
			continue
		}
		if strings.HasPrefix(line, "event: ") {
			eventLine = strings.TrimPrefix(line, "event: ")
		} else if strings.HasPrefix(line, "data: ") {
			dataLine = strings.TrimPrefix(line, "data: ")
		}
	}
	if eventLine != "message" || dataLine == "" {
		t.Fatalf("expected streamed message event, got event=%q data=%q", eventLine, dataLine)
	}
	if strings.Contains(dataLine, "Secret body must never leak") {
		t.Fatalf("SSE frame leaked message body: %s", dataLine)
	}
	var frame agentEventFrame
	if err := json.Unmarshal([]byte(dataLine), &frame); err != nil {
		t.Fatalf("invalid SSE JSON: %v", err)
	}
	if frame.MessageID != "SSE_MSG_1" || frame.ChatJID != "15550002222@s.whatsapp.net" {
		t.Fatalf("unexpected SSE metadata frame: %+v", frame)
	}
}

func TestSSEResumableLastEventIDAndIndexes(t *testing.T) {
	storeDir := t.TempDir()
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	// Verify high-throughput composite & partial SQLite indexes exist on chats and messages.
	expectedIndexes := []string{
		"idx_chats_last_message_time",
		"idx_messages_chat_timestamp",
		"idx_messages_timestamp",
		"idx_messages_sender",
		"idx_messages_chat_from_me_ts",
		"idx_messages_media_type_ts",
	}
	for _, idxName := range expectedIndexes {
		var count int
		if err := ms.db.QueryRow(`SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' AND name = ?`, idxName).Scan(&count); err != nil || count != 1 {
			t.Fatalf("expected SQLite index %s to exist (count=%d err=%v)", idxName, count, err)
		}
	}

	container, err := sqlstore.New(t.Context(), sqliteDriverName, sqliteMemoryDSN("sse_replay_test", true), waLog.Noop)
	if err != nil {
		t.Fatalf("sqlstore.New failed: %v", err)
	}
	defer container.Close()
	client := whatsmeow.NewClient(container.NewDevice(), waLog.Noop)

	const token = "synthetic-replay-token"
	server, _, err := startRESTServerWithToken(client, ms, 0, token)
	if err != nil {
		t.Fatalf("startRESTServerWithToken failed: %v", err)
	}
	defer server.Close()

	chatJID := "15550003333@s.whatsapp.net"
	_ = ms.StoreChat(chatJID, "Replay Contact", time.Now().UTC())
	_ = ms.StoreMessage("SSE_HIST_1", chatJID, chatJID, "History one", time.Now().UTC(), false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text", PayloadJSON: "{}"}, true)
	_ = ms.StoreMessage("SSE_HIST_2", chatJID, chatJID, "History two", time.Now().UTC().Add(time.Second), false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text", PayloadJSON: "{}"}, true)

	var seq1, seq2 int64
	if err := ms.db.QueryRow(`SELECT sequence FROM agent_events WHERE message_id = 'SSE_HIST_1'`).Scan(&seq1); err != nil || seq1 <= 0 {
		t.Fatalf("expected agent_events sequence for SSE_HIST_1, got seq=%d err=%v", seq1, err)
	}
	if err := ms.db.QueryRow(`SELECT sequence FROM agent_events WHERE message_id = 'SSE_HIST_2'`).Scan(&seq2); err != nil || seq2 <= seq1 {
		t.Fatalf("expected increasing sequence for SSE_HIST_2, got seq1=%d seq2=%d err=%v", seq1, seq2, err)
	}

	req, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/events/stream", nil)
	req.Header.Set("X-BOB-Bridge-Token", token)
	req.Header.Set("Last-Event-ID", strconv.FormatInt(seq1, 10))
	httpClient := &http.Client{Timeout: 5 * time.Second}
	resp, err := httpClient.Do(req)
	if err != nil {
		t.Fatalf("replay SSE request failed: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 SSE stream, got %d", resp.StatusCode)
	}

	scanner := bufio.NewScanner(resp.Body)
	if !scanner.Scan() || scanner.Text() != ": connected" {
		t.Fatalf("expected connected comment, got %q (err=%v)", scanner.Text(), scanner.Err())
	}

	readNextFrame := func() (string, string, agentEventFrame) {
		var idLine, eventLine, dataLine string
		for scanner.Scan() {
			line := scanner.Text()
			if line == "" {
				if dataLine != "" {
					break
				}
				continue
			}
			switch {
			case strings.HasPrefix(line, "id: "):
				idLine = strings.TrimPrefix(line, "id: ")
			case strings.HasPrefix(line, "event: "):
				eventLine = strings.TrimPrefix(line, "event: ")
			case strings.HasPrefix(line, "data: "):
				dataLine = strings.TrimPrefix(line, "data: ")
			}
		}
		var parsed agentEventFrame
		if err := json.Unmarshal([]byte(dataLine), &parsed); err != nil {
			t.Fatalf("failed parsing SSE data %q: %v", dataLine, err)
		}
		return idLine, eventLine, parsed
	}

	// First event delivered after Last-Event-ID=seq1 must be replayed SSE_HIST_2 with id=seq2.
	gotID, gotEvent, gotFrame := readNextFrame()
	if gotID != strconv.FormatInt(seq2, 10) || gotEvent != "message" || gotFrame.MessageID != "SSE_HIST_2" {
		t.Fatalf("expected replayed SSE_HIST_2 (id=%d), got id=%q event=%q frame=%+v", seq2, gotID, gotEvent, gotFrame)
	}

	// Subsequent live message arrives with id=seq3 > seq2.
	_ = ms.StoreMessage("SSE_LIVE_3", chatJID, chatJID, "Live three", time.Now().UTC().Add(2*time.Second), false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text", PayloadJSON: "{}"}, true)
	liveID, liveEvent, liveFrame := readNextFrame()
	if liveEvent != "message" || liveFrame.MessageID != "SSE_LIVE_3" || liveFrame.Sequence <= seq2 || liveID != strconv.FormatInt(liveFrame.Sequence, 10) {
		t.Fatalf("expected live SSE_LIVE_3 with sequence > %d, got id=%q event=%q frame=%+v", seq2, liveID, liveEvent, liveFrame)
	}
}
