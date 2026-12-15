package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

func TestReadMutationFileBindsExactBytes(t *testing.T) {
	path := filepath.Join(t.TempDir(), "payload.bin")
	if err := os.WriteFile(path, []byte("first payload"), 0600); err != nil {
		t.Fatal(err)
	}
	data, firstDigest, err := readMutationFile(path, 1024)
	if err != nil || string(data) != "first payload" || len(firstDigest) != 64 {
		t.Fatalf("exact payload was not read: data=%q digest=%q err=%v", data, firstDigest, err)
	}
	if err := os.WriteFile(path, []byte("second payload"), 0600); err != nil {
		t.Fatal(err)
	}
	_, secondDigest, err := readMutationFile(path, 1024)
	if err != nil || secondDigest == firstDigest {
		t.Fatalf("changed bytes retained the same operation identity: first=%q second=%q err=%v", firstDigest, secondDigest, err)
	}
	if _, _, err := readMutationFile("relative.bin", 1024); err == nil {
		t.Fatal("relative mutation path was accepted")
	}
	if _, _, err := readMutationFile(path, 1); err == nil {
		t.Fatal("oversized mutation payload was accepted")
	}
}

func TestDescribeOutboundMediaPreservesDocumentIdentity(t *testing.T) {
	tests := []struct {
		path      string
		mediaType whatsmeow.MediaType
		mimeType  string
		fileName  string
	}{
		{"/tmp/Industrial Training Certificate.pdf", whatsmeow.MediaDocument, "application/pdf", "Industrial Training Certificate.pdf"},
		{"/tmp/report.DOCX", whatsmeow.MediaDocument, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "report.DOCX"},
		{"/tmp/data.xlsx", whatsmeow.MediaDocument, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "data.xlsx"},
		{"/tmp/archive.unknown", whatsmeow.MediaDocument, "application/octet-stream", "archive.unknown"},
		{"/tmp/photo.jpeg", whatsmeow.MediaImage, "image/jpeg", "photo.jpeg"},
		{"/tmp/video.mp4", whatsmeow.MediaVideo, "video/mp4", "video.mp4"},
	}
	for _, test := range tests {
		descriptor, err := describeOutboundMedia(test.path)
		if err != nil {
			t.Fatalf("describe %q: %v", test.path, err)
		}
		if descriptor.MediaType != test.mediaType || descriptor.MIMEType != test.mimeType || descriptor.FileName != test.fileName {
			t.Fatalf("unexpected descriptor for %q: %+v", test.path, descriptor)
		}
	}
}

func TestBuildDocumentMessageSetsWhatsAppFilenameAndMIME(t *testing.T) {
	descriptor, err := describeOutboundMedia("/tmp/Synthetic_Training_Certificate.pdf")
	if err != nil {
		t.Fatal(err)
	}
	upload := whatsmeow.UploadResponse{
		URL: "https://example.invalid/document", DirectPath: "/document",
		MediaKey: []byte("key"), FileEncSHA256: []byte("encrypted"), FileSHA256: []byte("plain"), FileLength: 1234,
	}
	document := buildDocumentMessage(descriptor, "certificate", upload)
	if document.GetFileName() != "Synthetic_Training_Certificate.pdf" {
		t.Fatalf("WhatsApp filename missing: %q", document.GetFileName())
	}
	if document.GetTitle() != document.GetFileName() {
		t.Fatalf("document title and filename diverged: title=%q filename=%q", document.GetTitle(), document.GetFileName())
	}
	if document.GetMimetype() != "application/pdf" || document.GetCaption() != "certificate" {
		t.Fatalf("document metadata incomplete: mime=%q caption=%q", document.GetMimetype(), document.GetCaption())
	}
	mediaType, fileName, _, _, _, _, fileLength := extractMediaInfo(&waProto.Message{DocumentMessage: document})
	if mediaType != "document" || fileName != document.GetFileName() || fileLength != 1234 {
		t.Fatalf("outbound persistence lost document identity: type=%q filename=%q length=%d", mediaType, fileName, fileLength)
	}
}

func TestSecureBridgeHandler(t *testing.T) {
	next := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusNoContent) })
	handler := secureBridgeHandler(next, "private-token")

	get := httptest.NewRequest(http.MethodGet, "/api/status", nil)
	getResponse := httptest.NewRecorder()
	handler.ServeHTTP(getResponse, get)
	if getResponse.Code != http.StatusNoContent {
		t.Fatalf("read-only status should remain available: %d", getResponse.Code)
	}
	privateRead := httptest.NewRequest(http.MethodGet, "/api/group/info", nil)
	privateReadResponse := httptest.NewRecorder()
	handler.ServeHTTP(privateReadResponse, privateRead)
	if privateReadResponse.Code != http.StatusUnauthorized {
		t.Fatalf("private bridge read was not rejected: %d", privateReadResponse.Code)
	}

	unauthorized := httptest.NewRequest(http.MethodPost, "/api/send", nil)
	unauthorizedResponse := httptest.NewRecorder()
	handler.ServeHTTP(unauthorizedResponse, unauthorized)
	if unauthorizedResponse.Code != http.StatusUnauthorized {
		t.Fatalf("unauthenticated mutation was not rejected: %d", unauthorizedResponse.Code)
	}

	authorized := httptest.NewRequest(http.MethodPost, "/api/send", nil)
	authorized.Header.Set("X-BOB-Bridge-Token", "private-token")
	authorizedResponse := httptest.NewRecorder()
	handler.ServeHTTP(authorizedResponse, authorized)
	if authorizedResponse.Code != http.StatusNoContent {
		t.Fatalf("authenticated mutation did not reach handler: %d", authorizedResponse.Code)
	}
	authorizedRead := httptest.NewRequest(http.MethodGet, "/api/group/info", nil)
	authorizedRead.Header.Set("X-BOB-Bridge-Token", "private-token")
	authorizedReadResponse := httptest.NewRecorder()
	handler.ServeHTTP(authorizedReadResponse, authorizedRead)
	if authorizedReadResponse.Code != http.StatusNoContent {
		t.Fatalf("authenticated private read did not reach handler: %d", authorizedReadResponse.Code)
	}
}

func TestSafeMediaFilenameRejectsTraversal(t *testing.T) {
	if got := safeMediaFilename("../../private.txt", "message-1", "document"); got != "private.txt" {
		t.Fatalf("unsafe basename: %q", got)
	}
	if got := safeMediaFilename(`..\..\invoice:12*?.pdf `, "message-1", "document"); strings.ContainsAny(got, `\/:*?"<>|`) || got != "invoice_12__.pdf" {
		t.Fatalf("unsafe Windows NTFS filename: %q", got)
	}
	if got := safeMediaFilename("", "message-1", "image"); got == "" || got == "." || got == ".." {
		t.Fatalf("missing safe fallback: %q", got)
	}
}

func TestMessageScopedMediaFilenamePreventsCollisions(t *testing.T) {
	first := messageScopedMediaFilename("image.jpg", "message-1", "image")
	second := messageScopedMediaFilename("image.jpg", "message-2", "image")
	if first == second {
		t.Fatalf("different messages received the same media path: %q", first)
	}
	if filepath.Ext(first) != ".jpg" {
		t.Fatalf("media extension was not preserved: %q", first)
	}
	if replayed := messageScopedMediaFilename("image_regenerated_name.jpg", "message-1", "image"); replayed != first {
		t.Fatalf("message path changed across replay: first=%q replayed=%q", first, replayed)
	}
}

func TestExtractDirectPathFromURLPreservesSignedQuery(t *testing.T) {
	mediaURL := "https://mmg.whatsapp.net/v/t62.7118-24/file.enc?ccb=11-4&oh=signed-value&oe=expiry"
	want := "/v/t62.7118-24/file.enc?ccb=11-4&oh=signed-value&oe=expiry"
	if got := extractDirectPathFromURL(mediaURL); got != want {
		t.Fatalf("signed media query was not preserved: got %q want %q", got, want)
	}
}

func TestExtractDirectPathFromURLRejectsNonAbsoluteURL(t *testing.T) {
	for _, input := range []string{"", "/v/file.enc?ccb=11-4", "://invalid"} {
		if got := extractDirectPathFromURL(input); got != "" {
			t.Fatalf("invalid media URL %q produced direct path %q", input, got)
		}
	}
}

func TestExtractMessageSemantics(t *testing.T) {
	poll := &waProto.Message{PollCreationMessage: &waProto.PollCreationMessage{
		Name: proto.String("Choose"),
		Options: []*waProto.PollCreationMessage_Option{
			{OptionName: proto.String("One")}, {OptionName: proto.String("Two")},
		},
		SelectableOptionsCount: proto.Uint32(1),
	}}
	semantics := extractMessageSemantics(poll)
	if semantics.Kind != "poll" || semantics.SearchText != "Choose" || !strings.Contains(semantics.PayloadJSON, `"options":["One","Two"]`) {
		t.Fatalf("poll semantics incomplete: %+v", semantics)
	}

	reply := &waProto.Message{ExtendedTextMessage: &waProto.ExtendedTextMessage{
		Text: proto.String("answer"),
		ContextInfo: &waProto.ContextInfo{
			StanzaID: proto.String("quoted-id"), Participant: proto.String("15550001111@s.whatsapp.net"),
			IsForwarded: proto.Bool(true), ForwardingScore: proto.Uint32(2),
		},
	}}
	semantics = extractMessageSemantics(reply)
	if semantics.Kind != "reply" || semantics.QuotedMessageID != "quoted-id" || !semantics.IsForwarded || semantics.ForwardingScore != 2 {
		t.Fatalf("reply/forward semantics incomplete: %+v", semantics)
	}

	location := &waProto.Message{LocationMessage: &waProto.LocationMessage{
		DegreesLatitude: proto.Float64(12.5), DegreesLongitude: proto.Float64(73.1),
		Name: proto.String("Place"), Address: proto.String("Road"),
	}}
	semantics = extractMessageSemantics(location)
	if semantics.Kind != "location" || semantics.SearchText != "Place Road" || !strings.Contains(semantics.PayloadJSON, `"latitude":12.5`) {
		t.Fatalf("location semantics incomplete: %+v", semantics)
	}

	sticker := &waProto.Message{StickerMessage: &waProto.StickerMessage{Mimetype: proto.String("image/webp"), IsAnimated: proto.Bool(true), FileLength: proto.Uint64(42)}}
	semantics = extractMessageSemantics(sticker)
	if semantics.Kind != "sticker" || !strings.Contains(semantics.PayloadJSON, `"animated":true`) {
		t.Fatalf("sticker semantics incomplete: %+v", semantics)
	}
}

func TestClassifyMediaDownloadErrorDoesNotLeakInternals(t *testing.T) {
	code, message, retryable := classifyMediaDownloadError(
		fmt.Errorf("wrapped private detail: %w", whatsmeow.ErrMediaDownloadFailedWith410),
	)
	if code != "media_expired_or_unavailable" || retryable {
		t.Fatalf("unexpected expired-media classification: code=%q retryable=%t", code, retryable)
	}
	if strings.Contains(message, "private detail") {
		t.Fatalf("private error detail leaked: %q", message)
	}
	code, _, retryable = classifyMediaDownloadError(context.DeadlineExceeded)
	if code != "media_download_interrupted" || !retryable {
		t.Fatalf("interrupted download was not retryable: code=%q retryable=%t", code, retryable)
	}
}

func TestParseBridgeArgs(t *testing.T) {
	phone, pairOnly := parseBridgeArgs([]string{"--pair-only", "15551234567"}, "")
	if phone != "15551234567" || !pairOnly {
		t.Fatalf("unexpected pairing arguments: phone=%q pairOnly=%t", phone, pairOnly)
	}
	phone, pairOnly = parseBridgeArgs(nil, "15557654321")
	if phone != "15557654321" || pairOnly {
		t.Fatalf("environment pairing arguments lost: phone=%q pairOnly=%t", phone, pairOnly)
	}
}

func TestWaitForPairingRequiresExplicitSuccess(t *testing.T) {
	for _, tc := range []struct {
		name    string
		updates []whatsmeow.QRChannelItem
		wantErr string
	}{
		{"success", []whatsmeow.QRChannelItem{whatsmeow.QRChannelSuccess}, ""},
		{"timeout", []whatsmeow.QRChannelItem{whatsmeow.QRChannelTimeout}, "expired"},
		{"rejected", []whatsmeow.QRChannelItem{whatsmeow.QRChannelClientOutdated}, "rejected"},
		{"closed", nil, "closed before success"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			updates := make(chan whatsmeow.QRChannelItem, len(tc.updates)+2)
			updates <- whatsmeow.QRChannelItem{Event: whatsmeow.QRChannelEventCode, Code: "first"}
			updates <- whatsmeow.QRChannelItem{Event: whatsmeow.QRChannelEventCode, Code: "second"}
			for _, update := range tc.updates {
				updates <- update
			}
			close(updates)
			var displayed []string
			err := waitForPairing(context.Background(), updates, func(code string) error {
				displayed = append(displayed, code)
				return nil
			})
			if tc.wantErr == "" && err != nil || tc.wantErr != "" && (err == nil || !strings.Contains(err.Error(), tc.wantErr)) {
				t.Fatalf("waitForPairing error = %v, want %q", err, tc.wantErr)
			}
			if strings.Join(displayed, ",") != "first,second" {
				t.Fatalf("rotated codes not displayed in order: %v", displayed)
			}
		})
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := waitForPairing(ctx, nil, nil); !errors.Is(err, context.Canceled) {
		t.Fatalf("cancelled pairing did not stop: %v", err)
	}
}

func TestBridgeIngestionSearchAndLoopbackHealth(t *testing.T) {
	t.Chdir(t.TempDir())
	t.Setenv("WHATSAPP_BRIDGE_TOKEN", "synthetic-bridge-token")
	store, err := NewMessageStore()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { store.Close() })
	jid := types.NewJID("15555550123", types.DefaultUserServer)
	event := &events.Message{
		Info: types.MessageInfo{
			MessageSource: types.MessageSource{Chat: jid, Sender: jid},
			ID:            "synthetic-inbound",
			Timestamp:     time.Now(),
		},
		Message: &waProto.Message{Conversation: proto.String("readinessfixture")},
	}
	// Exercise the real event handler twice to model delivery replay.
	handleMessage(nil, store, event, waLog.Noop)
	handleMessage(nil, store, event, waLog.Noop)
	for _, check := range []string{
		`SELECT count(*) FROM messages WHERE id = 'synthetic-inbound'`,
		`SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'readinessfixture'`,
		`SELECT count(*) FROM agent_events WHERE message_id = 'synthetic-inbound' AND event_kind = 'message'`,
	} {
		var rows int
		if err := store.db.QueryRow(check).Scan(&rows); err != nil || rows != 1 {
			t.Fatalf("%s: rows=%d err=%v; want one", check, rows, err)
		}
	}

	server, exited, err := startRESTServer(nil, store, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		server.Close()
		select {
		case err := <-exited:
			if !errors.Is(err, http.ErrServerClosed) {
				t.Errorf("unexpected serve result: %v", err)
			}
		case <-time.After(time.Second):
			t.Error("loopback server did not stop")
		}
	})
	addr, err := net.ResolveTCPAddr("tcp4", server.Addr)
	if err != nil || !addr.IP.IsLoopback() {
		t.Fatalf("unexpected bridge address: %q (%v)", server.Addr, err)
	}
	if duplicate, _, err := startRESTServer(nil, store, addr.Port); err == nil {
		duplicate.Close()
		t.Fatal("bridge reported startup on a port that is already in use")
	}
	httpClient := &http.Client{Timeout: 2 * time.Second}
	response, err := httpClient.Get("http://" + server.Addr + "/api/status")
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	var health struct {
		Success    bool   `json:"success"`
		Bridge     string `json:"bridge"`
		StoreID    string `json:"store_id"`
		Connected  bool   `json:"connected"`
		LoggedIn   bool   `json:"logged_in"`
		Operations struct {
			Storage struct {
				Healthy    bool   `json:"healthy"`
				LastStored string `json:"last_stored_at"`
			} `json:"storage"`
		} `json:"operations"`
	}
	if err := json.NewDecoder(response.Body).Decode(&health); err != nil {
		t.Fatal(err)
	}
	if response.StatusCode != http.StatusOK || !health.Success || health.Bridge != "bob-whatsapp-mcp" ||
		health.StoreID != bridgeStoreFingerprint(store.storeDir) || health.Connected || health.LoggedIn ||
		!health.Operations.Storage.Healthy || health.Operations.Storage.LastStored == "" {
		t.Fatalf("unexpected synthetic bridge health: HTTP %d, %+v", response.StatusCode, health)
	}

	unauthResp, err := httpClient.Get("http://" + server.Addr + "/api/bridge-identity")
	if err != nil {
		t.Fatal(err)
	}
	unauthResp.Body.Close()
	if unauthResp.StatusCode == http.StatusOK {
		t.Fatalf("expected /api/bridge-identity to require token authentication")
	}

	authedStoreDir := t.TempDir()
	authedStore, err := NewMessageStoreAt(authedStoreDir)
	if err != nil {
		t.Fatal(err)
	}
	defer authedStore.Close()
	authedServer, authedExit, err := startRESTServerWithToken(nil, authedStore, 0, "identity-secret")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		authedServer.Close()
		<-authedExit
	})
	idReq, _ := http.NewRequest(http.MethodGet, "http://"+authedServer.Addr+"/api/bridge-identity", nil)
	idReq.Header.Set("X-BOB-Bridge-Token", "identity-secret")
	idResp, err := httpClient.Do(idReq)
	if err != nil {
		t.Fatal(err)
	}
	defer idResp.Body.Close()
	var idPayload struct {
		Success bool   `json:"success"`
		Bridge  string `json:"bridge"`
		StoreID string `json:"store_id"`
	}
	if err := json.NewDecoder(idResp.Body).Decode(&idPayload); err != nil {
		t.Fatal(err)
	}
	if idResp.StatusCode != http.StatusOK || !idPayload.Success || idPayload.Bridge != "bob-whatsapp-mcp" ||
		idPayload.StoreID != bridgeStoreFingerprint(authedStoreDir) {
		t.Fatalf("unexpected authenticated bridge identity: HTTP %d, %+v", idResp.StatusCode, idPayload)
	}
}

func TestBuildReplyMessagePreservesExactTarget(t *testing.T) {
	req := ReplyMessageRequest{
		ChatJID: "15550001111@s.whatsapp.net", Message: "exact reply",
		QuotedMessageID: "quoted-id", QuotedSenderJID: "15550002222@s.whatsapp.net",
		QuotedText: "quoted text", IdempotencyKey: "reply-operation",
	}
	message, err := buildReplyMessage(req)
	if err != nil {
		t.Fatal(err)
	}
	extended := message.GetExtendedTextMessage()
	if extended.GetText() != "exact reply" {
		t.Fatalf("reply text changed: %q", extended.GetText())
	}
	contextInfo := extended.GetContextInfo()
	if contextInfo.GetStanzaID() != "quoted-id" || contextInfo.GetParticipant() != req.QuotedSenderJID {
		t.Fatalf("quoted identity was not preserved: %+v", contextInfo)
	}
	if contextInfo.GetQuotedMessage().GetConversation() != "quoted text" {
		t.Fatalf("quoted content changed")
	}
}

func TestBuildReplyMessageRejectsIncompleteIdentity(t *testing.T) {
	for _, req := range []ReplyMessageRequest{
		{ChatJID: "15550001111@s.whatsapp.net", Message: "reply", QuotedSenderJID: "15550002222@s.whatsapp.net"},
		{ChatJID: "15550001111@s.whatsapp.net", Message: "reply", QuotedMessageID: "id", QuotedSenderJID: "not-a-jid"},
	} {
		if _, err := buildReplyMessage(req); err == nil {
			t.Fatalf("invalid reply identity was accepted: %+v", req)
		}
	}
}

func TestValidateMutationIdentity(t *testing.T) {
	jid, err := validateMutationIdentity("15550001111@s.whatsapp.net", "stable-operation")
	if err != nil || jid.User != "15550001111" {
		t.Fatalf("valid mutation identity rejected: jid=%s err=%v", jid, err)
	}
	for _, input := range [][2]string{{"", "operation"}, {"not-a-jid", "operation"}, {"15550001111@s.whatsapp.net", ""}} {
		if _, err := validateMutationIdentity(input[0], input[1]); err == nil {
			t.Fatalf("invalid mutation identity accepted: %+v", input)
		}
	}
}

func TestMessageIdentityUsesCompositeKeyAndDeletionState(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("message-identity-test", false))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`CREATE TABLE messages (
		id TEXT, chat_jid TEXT, sender TEXT, content TEXT, is_from_me BOOLEAN, deleted_at TIMESTAMP,
		PRIMARY KEY(id, chat_jid)
	);
	INSERT INTO messages VALUES ('same-id', 'first@s.whatsapp.net', 'sender-one', 'first', 0, NULL);
	INSERT INTO messages VALUES ('same-id', 'second@s.whatsapp.net', 'sender-two', 'second', 1, CURRENT_TIMESTAMP);`)
	if err != nil {
		t.Fatal(err)
	}
	store := &MessageStore{db: db}
	sender, content, fromMe, deleted, err := store.messageIdentity("same-id", "first@s.whatsapp.net")
	if err != nil || sender != "sender-one" || content != "first" || fromMe || deleted {
		t.Fatalf("wrong live identity: sender=%q content=%q fromMe=%t deleted=%t err=%v", sender, content, fromMe, deleted, err)
	}
	_, _, fromMe, deleted, err = store.messageIdentity("same-id", "second@s.whatsapp.net")
	if err != nil || !fromMe || !deleted {
		t.Fatalf("deleted sent identity was not preserved: fromMe=%t deleted=%t err=%v", fromMe, deleted, err)
	}
}

func TestBridgeOperationIdempotency(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("idempotency-test", false))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`CREATE TABLE bridge_operations (
		idempotency_key TEXT PRIMARY KEY,
		operation TEXT NOT NULL,
		status TEXT NOT NULL,
		result_message TEXT,
		whatsapp_message_id TEXT,
		created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
		updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
	)`)
	if err != nil {
		t.Fatal(err)
	}
	store := &MessageStore{db: db}
	status, _, reserved, err := store.reserveBridgeOperation("draft-1", "send_message")
	if err != nil || !reserved || status != "pending" {
		t.Fatalf("first reservation failed: status=%s reserved=%v err=%v", status, reserved, err)
	}
	status, _, reserved, err = store.reserveBridgeOperation("draft-1", "send_message")
	if err != nil || reserved || status != "pending" {
		t.Fatalf("duplicate pending reservation was not blocked")
	}
	if err := store.finishBridgeOperation("draft-1", "sent", "accepted", "wa-message-1"); err != nil {
		t.Fatal(err)
	}
	status, message, reserved, err := store.reserveBridgeOperation("draft-1", "send_message")
	if err != nil || reserved || status != "sent" || message != "accepted" {
		t.Fatalf("completed result was not replayed safely")
	}
	if store.bridgeOperationMessageID("draft-1") != "wa-message-1" {
		t.Fatalf("WhatsApp message ID was not correlated")
	}
}

func TestBridgeOperationFingerprintBindsExactPayload(t *testing.T) {
	first := bridgeOperationFingerprint("edit_message", "chat", "message", "first text")
	repeated := bridgeOperationFingerprint("edit_message", "chat", "message", "first text")
	altered := bridgeOperationFingerprint("edit_message", "chat", "message", "altered text")
	if first != repeated {
		t.Fatal("identical operation payload did not produce stable identity")
	}
	if first == altered {
		t.Fatal("altered operation payload reused the same identity")
	}
}

func TestValidateGroupActionRequest(t *testing.T) {
	valid := []GroupActionRequest{
		{Action: "create", Name: "Test Group", Participants: []string{"15550001111@s.whatsapp.net"}, IdempotencyKey: "create-1"},
		{Action: "participants", GroupJID: "123@g.us", ParticipantAction: "promote", Participants: []string{"15550001111@s.whatsapp.net"}, IdempotencyKey: "participants-1"},
		{Action: "set_member_add", GroupJID: "123@g.us", MemberAddMode: "admin_add", IdempotencyKey: "policy-1"},
		{Action: "join_invite", InviteCode: "invite-code", IdempotencyKey: "join-1"},
		{Action: "decide_join_requests", GroupJID: "123@g.us", Decision: "approve", Participants: []string{"15550001111@s.whatsapp.net"}, IdempotencyKey: "decision-1"},
	}
	for _, req := range valid {
		if err := validateGroupActionRequest(req); err != nil {
			t.Fatalf("valid group action rejected: action=%s err=%v", req.Action, err)
		}
	}
	invalid := []GroupActionRequest{
		{Action: "unknown", IdempotencyKey: "bad-1"},
		{Action: "leave", GroupJID: "not-a-jid", IdempotencyKey: "bad-2"},
		{Action: "participants", GroupJID: "123@g.us", ParticipantAction: "ban", Participants: []string{"15550001111@s.whatsapp.net"}, IdempotencyKey: "bad-3"},
		{Action: "set_member_add", GroupJID: "123@g.us", MemberAddMode: "everyone", IdempotencyKey: "bad-4"},
		{Action: "join_invite", IdempotencyKey: "bad-5"},
		{Action: "create", Name: "Test", Participants: []string{"invalid"}, IdempotencyKey: "bad-6"},
		{Action: "leave", GroupJID: "15550001111@s.whatsapp.net", IdempotencyKey: "bad-7"},
		{Action: "participants", GroupJID: "123@g.us", ParticipantAction: "add", Participants: []string{"another-group@g.us"}, IdempotencyKey: "bad-8"},
	}
	for _, req := range invalid {
		if err := validateGroupActionRequest(req); err == nil {
			t.Fatalf("invalid group action accepted: %+v", req)
		}
	}
}

func TestParseParticipantJIDsDeduplicates(t *testing.T) {
	participants, err := parseParticipantJIDs([]string{
		"15550001111@s.whatsapp.net", "15550001111@s.whatsapp.net", "15550002222@s.whatsapp.net",
	})
	if err != nil || len(participants) != 2 {
		t.Fatalf("participant normalization failed: count=%d err=%v", len(participants), err)
	}
}

func TestNormalizeRegistrationPhone(t *testing.T) {
	for input, expected := range map[string]string{"+15550001111": "+15550001111", "447700900123": "+447700900123"} {
		actual, err := normalizeRegistrationPhone(input)
		if err != nil || actual != expected {
			t.Fatalf("phone normalization failed: input=%q actual=%q err=%v", input, actual, err)
		}
	}
	for _, input := range []string{"123", "+1 555 000 1111", "not-a-phone", "+1234567890123456"} {
		if _, err := normalizeRegistrationPhone(input); err == nil {
			t.Fatalf("invalid phone accepted: %q", input)
		}
	}
}

func TestValidateAccountActionRequest(t *testing.T) {
	valid := []AccountActionRequest{
		{Action: "set_about", Text: "Available", IdempotencyKey: "about-1"},
		{Action: "set_display_name", Text: "Owner", IdempotencyKey: "name-1"},
		{Action: "reset_contact_qr", IdempotencyKey: "qr-1"},
		{Action: "set_privacy", PrivacyType: "online", PrivacyValue: "match_last_seen", IdempotencyKey: "privacy-1"},
		{Action: "set_disappearing_timer", DurationSeconds: 604800, IdempotencyKey: "timer-1"},
		{Action: "update_blocklist", UserJID: "15550001111@s.whatsapp.net", BlockAction: "block", IdempotencyKey: "block-1"},
	}
	for _, req := range valid {
		if err := validateAccountActionRequest(req); err != nil {
			t.Fatalf("valid account action rejected: action=%s err=%v", req.Action, err)
		}
	}
	invalid := []AccountActionRequest{
		{Action: "unknown", IdempotencyKey: "bad-1"},
		{Action: "set_privacy", PrivacyType: "online", PrivacyValue: "contacts", IdempotencyKey: "bad-2"},
		{Action: "set_privacy", PrivacyType: "readreceipts", PrivacyValue: "match_last_seen", IdempotencyKey: "bad-3"},
		{Action: "set_disappearing_timer", DurationSeconds: 12345, IdempotencyKey: "bad-4"},
		{Action: "update_blocklist", UserJID: "123@g.us", BlockAction: "block", IdempotencyKey: "bad-5"},
		{Action: "set_display_name", Text: "", IdempotencyKey: "bad-6"},
	}
	for _, req := range invalid {
		if err := validateAccountActionRequest(req); err == nil {
			t.Fatalf("invalid account action accepted: %+v", req)
		}
	}
}

func TestValidateRichMessageRequest(t *testing.T) {
	valid := []RichMessageRequest{
		{Action: "poll", Recipient: "15550001111@s.whatsapp.net", Question: "Choose", Options: []string{"One", "Two"}, SelectableCount: 1, IdempotencyKey: "poll-1"},
		{Action: "contact", Recipient: "15550001111@s.whatsapp.net", DisplayName: "Person", VCard: "BEGIN:VCARD\nVERSION:3.0\nFN:Person\nEND:VCARD", IdempotencyKey: "contact-1"},
		{Action: "location", Recipient: "15550001111@s.whatsapp.net", Latitude: 26.2, Longitude: 73.0, IdempotencyKey: "location-1"},
		{Action: "poll_vote", Recipient: "123@g.us", SourceChatJID: "123@g.us", SourceMessageID: "poll-id", SourceSenderJID: "15550002222@s.whatsapp.net", Options: []string{"One"}, IdempotencyKey: "vote-1"},
		{Action: "forward_text", Recipient: "15550001111@s.whatsapp.net", SourceChatJID: "123@g.us", SourceMessageID: "source-id", IdempotencyKey: "forward-1"},
	}
	for _, req := range valid {
		if err := validateRichMessageRequest(req); err != nil {
			t.Fatalf("valid rich message rejected: action=%s err=%v", req.Action, err)
		}
	}
	invalid := []RichMessageRequest{
		{Action: "poll", Recipient: "15550001111@s.whatsapp.net", Question: "Choose", Options: []string{"Same", "Same"}, SelectableCount: 1, IdempotencyKey: "bad-1"},
		{Action: "location", Recipient: "15550001111@s.whatsapp.net", Latitude: 91, Longitude: 73, IdempotencyKey: "bad-2"},
		{Action: "contact", Recipient: "15550001111@s.whatsapp.net", DisplayName: "Person", VCard: "not-vcard", IdempotencyKey: "bad-3"},
		{Action: "sticker", Recipient: "15550001111@s.whatsapp.net", StickerPath: "relative.webp", IdempotencyKey: "bad-4"},
		{Action: "poll_vote", Recipient: "15550001111@s.whatsapp.net", SourceChatJID: "123@g.us", SourceMessageID: "poll-id", SourceSenderJID: "15550002222@s.whatsapp.net", Options: []string{"One"}, IdempotencyKey: "bad-5"},
	}
	for _, req := range invalid {
		if err := validateRichMessageRequest(req); err == nil {
			t.Fatalf("invalid rich message accepted: %+v", req)
		}
	}
}

func TestValidateChannelActionRequest(t *testing.T) {
	valid := []ChannelActionRequest{
		{Action: "follow", ChannelJID: "123@newsletter", IdempotencyKey: "follow-1"},
		{Action: "mute", ChannelJID: "123@newsletter", Muted: true, IdempotencyKey: "mute-1"},
		{Action: "view", ChannelJID: "123@newsletter", ServerIDs: []int{1, 2}, IdempotencyKey: "view-1"},
		{Action: "react", ChannelJID: "123@newsletter", ServerID: 1, Reaction: "ok", IdempotencyKey: "react-1"},
	}
	for _, req := range valid {
		if err := validateChannelActionRequest(req); err != nil {
			t.Fatalf("valid channel action rejected: action=%s err=%v", req.Action, err)
		}
	}
	invalid := []ChannelActionRequest{
		{Action: "follow", ChannelJID: "123@g.us", IdempotencyKey: "bad-1"},
		{Action: "view", ChannelJID: "123@newsletter", ServerIDs: nil, IdempotencyKey: "bad-2"},
		{Action: "view", ChannelJID: "123@newsletter", ServerIDs: []int{1, 1}, IdempotencyKey: "bad-3"},
		{Action: "react", ChannelJID: "123@newsletter", ServerID: 0, IdempotencyKey: "bad-4"},
		{Action: "admin", ChannelJID: "123@newsletter", IdempotencyKey: "bad-5"},
	}
	for _, req := range invalid {
		if err := validateChannelActionRequest(req); err == nil {
			t.Fatalf("invalid channel action accepted: %+v", req)
		}
	}
}

func TestValidateStatusActionRequest(t *testing.T) {
	valid := []StatusActionRequest{
		{Action: "view", MessageID: "status-1", SenderJID: "15550001111@s.whatsapp.net", IdempotencyKey: "view-1"},
		{Action: "react", MessageID: "status-1", SenderJID: "15550001111@s.whatsapp.net", Reaction: "ok", IdempotencyKey: "react-1"},
	}
	for _, req := range valid {
		if err := validateStatusActionRequest(req); err != nil {
			t.Fatalf("valid Status action rejected: action=%s err=%v", req.Action, err)
		}
	}
	invalid := []StatusActionRequest{
		{Action: "publish", MessageID: "status-1", SenderJID: "15550001111@s.whatsapp.net", IdempotencyKey: "bad-1"},
		{Action: "view", MessageID: "", SenderJID: "15550001111@s.whatsapp.net", IdempotencyKey: "bad-2"},
		{Action: "react", MessageID: "status-1", SenderJID: "123@g.us", IdempotencyKey: "bad-3"},
	}
	for _, req := range invalid {
		if err := validateStatusActionRequest(req); err == nil {
			t.Fatalf("invalid Status action accepted: %+v", req)
		}
	}
}

func TestStoredSenderMatchesJID(t *testing.T) {
	jid, err := types.ParseJID("15550001111@s.whatsapp.net")
	if err != nil {
		t.Fatal(err)
	}
	for _, stored := range []string{"15550001111", "15550001111@s.whatsapp.net"} {
		if !storedSenderMatchesJID(stored, jid) {
			t.Fatalf("expected stored sender %q to match", stored)
		}
	}
	if storedSenderMatchesJID("15550002222@s.whatsapp.net", jid) {
		t.Fatal("different stored sender matched")
	}
}

func TestValidateRejectCallRequest(t *testing.T) {
	valid := RejectCallRequest{CallID: "call-1", CallerJID: "15550001111@s.whatsapp.net", IdempotencyKey: "reject-1"}
	if err := validateRejectCallRequest(valid); err != nil {
		t.Fatalf("valid reject request rejected: %v", err)
	}
	for _, req := range []RejectCallRequest{
		{CallerJID: valid.CallerJID, IdempotencyKey: "reject-1"},
		{CallID: "call-1", CallerJID: "123@g.us", IdempotencyKey: "reject-1"},
		{CallID: "call-1", CallerJID: valid.CallerJID},
	} {
		if err := validateRejectCallRequest(req); err == nil {
			t.Fatalf("invalid reject request accepted: %+v", req)
		}
	}
}

func TestCallEventPersistenceAndOfferIdentity(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("call-events-test", false))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`CREATE TABLE call_events (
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
	)`)
	if err != nil {
		t.Fatal(err)
	}
	creator, _ := types.ParseJID("15550001111@s.whatsapp.net")
	store := &MessageStore{db: db}
	meta := types.BasicCallMeta{CallID: "call-1", CallCreator: creator, From: creator, Timestamp: time.Now()}
	if err = store.recordCallEvent("offer", meta, "audio", ""); err != nil {
		t.Fatal(err)
	}
	if err = store.recordCallEvent("offer", meta, "video", "updated"); err != nil {
		t.Fatal(err)
	}
	resolved, err := store.callOfferIdentity("call-1")
	if err != nil || resolved.String() != creator.String() {
		t.Fatalf("recorded offer identity mismatch: jid=%s err=%v", resolved, err)
	}
	var count int
	var media string
	if err = db.QueryRow("SELECT COUNT(*), media FROM call_events WHERE call_id = 'call-1'").Scan(&count, &media); err != nil {
		t.Fatal(err)
	}
	if count != 1 || media != "video" {
		t.Fatalf("call event upsert failed: count=%d media=%q", count, media)
	}
	if err = store.recordCallEvent("terminate", meta, "", "ended"); err != nil {
		t.Fatal(err)
	}
	if _, err = store.callOfferIdentity("call-1"); err == nil {
		t.Fatal("terminated call remained rejectable")
	}
}

func TestOperationalEventAndReceiptPersistence(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("operations-test", false))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`
		CREATE TABLE bridge_events (
			id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
			detail TEXT NOT NULL DEFAULT '', occurred_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
		);
		CREATE TABLE message_receipts (
			message_id TEXT NOT NULL, chat_jid TEXT NOT NULL, receipt_type TEXT NOT NULL,
			receipt_timestamp TIMESTAMP NOT NULL, message_sender TEXT NOT NULL DEFAULT '',
			PRIMARY KEY(message_id, chat_jid, receipt_type, message_sender)
		);
		CREATE TABLE agent_events (
			sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_kind TEXT NOT NULL,
			message_id TEXT NOT NULL, chat_jid TEXT NOT NULL, actor_jid TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL, dedupe_key TEXT NOT NULL UNIQUE
		);`)
	if err != nil {
		t.Fatal(err)
	}
	store := &MessageStore{db: db}
	if err := store.recordBridgeEvent("connected", ""); err != nil {
		t.Fatal(err)
	}
	receipt := &events.Receipt{
		MessageSource: types.MessageSource{Chat: types.NewJID("synthetic-chat", types.DefaultUserServer)},
		MessageIDs:    []types.MessageID{"message-1", "message-2"},
		Timestamp:     time.Unix(1_700_000_000, 0),
		Type:          types.ReceiptTypeRead,
	}
	if err := store.recordReceipt(receipt); err != nil {
		t.Fatal(err)
	}
	summary := store.operationalSummary()
	if summary["event_count"] != 1 || summary["receipt_count"] != 2 {
		t.Fatalf("unexpected operational summary: %#v", summary)
	}
	latest := summary["latest_event"].(map[string]string)
	if latest["type"] != "connected" {
		t.Fatalf("latest event not preserved: %#v", latest)
	}
}

func TestMessageMutationLedger(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("mutation-test", false))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`
		CREATE TABLE messages(
			id TEXT, chat_jid TEXT, content TEXT, edited_at TIMESTAMP, deleted_at TIMESTAMP,
			PRIMARY KEY(id, chat_jid)
		);
		CREATE TABLE message_events(
			id INTEGER PRIMARY KEY AUTOINCREMENT, event_kind TEXT, target_message_id TEXT,
			chat_jid TEXT, actor_jid TEXT DEFAULT '', value TEXT DEFAULT '',
			source_message_id TEXT DEFAULT '', occurred_at TIMESTAMP,
			UNIQUE(event_kind, target_message_id, chat_jid, actor_jid, source_message_id)
		);
		CREATE TABLE message_reactions(
			target_message_id TEXT, chat_jid TEXT, actor_jid TEXT, emoji TEXT, updated_at TIMESTAMP,
			PRIMARY KEY(target_message_id, chat_jid, actor_jid)
		);
		CREATE TABLE agent_events (
			sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_kind TEXT NOT NULL,
			message_id TEXT NOT NULL, chat_jid TEXT NOT NULL, actor_jid TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL, dedupe_key TEXT NOT NULL UNIQUE
		);
		INSERT INTO messages(id, chat_jid, content) VALUES ('target', 'chat@s.whatsapp.net', 'original');`)
	if err != nil {
		t.Fatal(err)
	}
	store := &MessageStore{db: db}
	chat := types.NewJID("chat", types.DefaultUserServer)
	actor := types.NewJID("actor", types.DefaultUserServer)
	now := time.Unix(1_700_000_000, 0)
	key := &waProto.MessageKey{ID: proto.String("target")}

	edit := &events.Message{
		Info: types.MessageInfo{
			MessageSource: types.MessageSource{Chat: chat, Sender: actor},
			ID:            "edit-event", Timestamp: now, Edit: types.EditAttributeMessageEdit,
		},
		Message:    &waProto.Message{Conversation: proto.String("corrected")},
		RawMessage: &waProto.Message{ProtocolMessage: &waProto.ProtocolMessage{Key: key, Type: waProto.ProtocolMessage_MESSAGE_EDIT.Enum()}},
		IsEdit:     true,
	}
	if handled, err := store.applyMessageMutation(edit); !handled || err != nil {
		t.Fatalf("edit was not applied: handled=%v err=%v", handled, err)
	}

	reaction := &events.Message{
		Info: types.MessageInfo{
			MessageSource: types.MessageSource{Chat: chat, Sender: actor},
			ID:            "reaction-event", Timestamp: now.Add(time.Second),
		},
		Message: &waProto.Message{ReactionMessage: &waProto.ReactionMessage{
			Key: key, Text: proto.String("🙏"), SenderTimestampMS: proto.Int64(now.UnixMilli()),
		}},
	}
	if handled, err := store.applyMessageMutation(reaction); !handled || err != nil {
		t.Fatalf("reaction was not applied: handled=%v err=%v", handled, err)
	}

	revoke := &events.Message{
		Info: types.MessageInfo{
			MessageSource: types.MessageSource{Chat: chat, Sender: actor},
			ID:            "revoke-event", Timestamp: now.Add(2 * time.Second), Edit: types.EditAttributeSenderRevoke,
		},
		RawMessage: &waProto.Message{ProtocolMessage: &waProto.ProtocolMessage{Key: key, Type: waProto.ProtocolMessage_REVOKE.Enum()}},
	}
	if handled, err := store.applyMessageMutation(revoke); !handled || err != nil {
		t.Fatalf("revoke was not applied: handled=%v err=%v", handled, err)
	}

	var content string
	var editedAt, deletedAt interface{}
	if err := db.QueryRow(`SELECT content, edited_at, deleted_at FROM messages WHERE id='target'`).Scan(&content, &editedAt, &deletedAt); err != nil {
		t.Fatal(err)
	}
	if content != "corrected" || editedAt == nil || deletedAt == nil {
		t.Fatalf("message state not preserved: content=%q edited=%v deleted=%v", content, editedAt, deletedAt)
	}
	var emoji string
	if err := db.QueryRow(`SELECT emoji FROM message_reactions WHERE target_message_id='target'`).Scan(&emoji); err != nil || emoji != "🙏" {
		t.Fatalf("reaction state not preserved: emoji=%q err=%v", emoji, err)
	}
	var eventCount int
	if err := db.QueryRow(`SELECT COUNT(*) FROM message_events`).Scan(&eventCount); err != nil || eventCount != 3 {
		t.Fatalf("expected three mutation events, got %d err=%v", eventCount, err)
	}
}

func TestMessageReplayPreservesMutationStateAndForeignKeys(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("replay-test", true))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, err = db.Exec(`
		CREATE TABLE chats(jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
		CREATE TABLE messages(
			id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP,
			is_from_me BOOLEAN, media_type TEXT, filename TEXT, url TEXT, media_key BLOB,
			file_sha256 BLOB, file_enc_sha256 BLOB, file_length INTEGER,
			edited_at TIMESTAMP, deleted_at TIMESTAMP,
			message_kind TEXT NOT NULL DEFAULT '', structured_data TEXT NOT NULL DEFAULT '{}',
			quoted_message_id TEXT NOT NULL DEFAULT '', quoted_sender_jid TEXT NOT NULL DEFAULT '',
			is_forwarded BOOLEAN NOT NULL DEFAULT 0, forwarding_score INTEGER NOT NULL DEFAULT 0,
			PRIMARY KEY(id, chat_jid), FOREIGN KEY(chat_jid) REFERENCES chats(jid)
		);
		CREATE TABLE dependent(
			message_id TEXT, chat_jid TEXT,
			FOREIGN KEY(message_id, chat_jid) REFERENCES messages(id, chat_jid)
		);
		CREATE TABLE agent_events (
			sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_kind TEXT NOT NULL,
			message_id TEXT NOT NULL, chat_jid TEXT NOT NULL, actor_jid TEXT NOT NULL DEFAULT '',
			occurred_at TIMESTAMP NOT NULL, dedupe_key TEXT NOT NULL UNIQUE
		);`)
	if err != nil {
		t.Fatal(err)
	}
	store := &MessageStore{db: db}
	baseTime := time.Unix(1_700_000_000, 0)
	if err := store.StoreChat("chat", "Original name", baseTime); err != nil {
		t.Fatal(err)
	}
	if err := store.StoreMessage("message", "chat", "sender", "original", baseTime, false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text", PayloadJSON: "{}"}, true); err != nil {
		t.Fatal(err)
	}
	if err := store.StoreMessage("rich-message", "chat", "sender", "", baseTime, false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "contact", PayloadJSON: `{"display_name":"Person"}`}, true); err != nil {
		t.Fatalf("rich-only message was dropped: %v", err)
	}
	if _, err := db.Exec(`INSERT INTO dependent(message_id, chat_jid) VALUES ('message', 'chat')`); err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`UPDATE messages SET content='edited', edited_at=? WHERE id='message' AND chat_jid='chat'`, baseTime.Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	if err := store.StoreChat("chat", "Updated name", baseTime.Add(2*time.Second)); err != nil {
		t.Fatal(err)
	}
	if err := store.StoreMessage("message", "chat", "sender", "stale history", baseTime, false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text", PayloadJSON: "{}"}, false); err != nil {
		t.Fatal(err)
	}
	var content, name string
	var dependentCount, agentEventCount int
	if err := db.QueryRow(`SELECT content FROM messages WHERE id='message'`).Scan(&content); err != nil {
		t.Fatal(err)
	}
	if err := db.QueryRow(`SELECT name FROM chats WHERE jid='chat'`).Scan(&name); err != nil {
		t.Fatal(err)
	}
	if err := db.QueryRow(`SELECT COUNT(*) FROM dependent`).Scan(&dependentCount); err != nil {
		t.Fatal(err)
	}
	if err := db.QueryRow(`SELECT COUNT(*) FROM agent_events`).Scan(&agentEventCount); err != nil {
		t.Fatal(err)
	}
	var richKind, richPayload string
	if err := db.QueryRow(`SELECT message_kind, structured_data FROM messages WHERE id='rich-message'`).Scan(&richKind, &richPayload); err != nil {
		t.Fatal(err)
	}
	if content != "edited" || name != "Updated name" || dependentCount != 1 || agentEventCount != 2 || richKind != "contact" || richPayload == "" {
		t.Fatalf("replay damaged state: content=%q name=%q dependent=%d agent_events=%d", content, name, dependentCount, agentEventCount)
	}
}

func TestValidateReactionRequestAllowsRemoval(t *testing.T) {
	if err := validateReactionRequest(ReactionRequest{
		Recipient:      "15555550123@s.whatsapp.net",
		MessageID:      "message-id",
		Emoji:          "",
		IdempotencyKey: "reaction-operation-id",
	}); err != nil {
		t.Fatalf("empty emoji must represent reaction removal: %v", err)
	}
	if err := validateReactionRequest(ReactionRequest{MessageID: "message-id", IdempotencyKey: "operation"}); err == nil {
		t.Fatal("missing recipient was accepted")
	}
	if err := validateReactionRequest(ReactionRequest{Recipient: "15555550123@s.whatsapp.net", IdempotencyKey: "operation"}); err == nil {
		t.Fatal("missing message ID was accepted")
	}
	if err := validateReactionRequest(ReactionRequest{Recipient: "15555550123@s.whatsapp.net", MessageID: "message-id"}); err == nil {
		t.Fatal("missing idempotency key was accepted")
	}
}

func TestResolveReactionTargetSenderPreservesDirectLIDAndGroupParticipant(t *testing.T) {
	own := types.NewJID("owner", types.DefaultUserServer)
	lidChat := types.NewJID("direct-lid", types.HiddenUserServer)
	resolved, err := resolveReactionTargetSender("legacy-user-only", false, lidChat, &own)
	if err != nil || resolved.String() != lidChat.String() {
		t.Fatalf("direct LID sender was rewritten: resolved=%s err=%v", resolved, err)
	}
	group := types.NewJID("group", types.GroupServer)
	participant := types.NewJID("participant", types.DefaultUserServer)
	resolved, err = resolveReactionTargetSender(participant.String(), false, group, &own)
	if err != nil || resolved.String() != participant.String() {
		t.Fatalf("group participant was not preserved: resolved=%s err=%v", resolved, err)
	}
	resolved, err = resolveReactionTargetSender("ignored", true, group, &own)
	if err != nil || resolved.String() != own.String() {
		t.Fatalf("own-message sender was not preserved: resolved=%s err=%v", resolved, err)
	}
}

func TestValidateRevokeRequestRequiresStableIdempotencyKey(t *testing.T) {
	valid := RevokeRequest{ChatJID: "15555550123@s.whatsapp.net", MessageID: "message-id", IdempotencyKey: "stable-operation-id"}
	if err := validateRevokeRequest(valid); err != nil {
		t.Fatalf("valid revoke request rejected: %v", err)
	}
	valid.IdempotencyKey = ""
	if err := validateRevokeRequest(valid); err == nil {
		t.Fatal("revoke request without idempotency key was accepted")
	}
}

func TestMigrateMessageClassificationForeignKey(t *testing.T) {
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN("migration-test", true))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()

	_, err = db.Exec(`
		CREATE TABLE chats(jid TEXT PRIMARY KEY);
		CREATE TABLE messages(
			id TEXT, chat_jid TEXT,
			PRIMARY KEY(id, chat_jid),
			FOREIGN KEY(chat_jid) REFERENCES chats(jid)
		);
		CREATE TABLE message_classification(
			message_id TEXT PRIMARY KEY,
			chat_jid TEXT NOT NULL,
			sender TEXT NOT NULL,
			category TEXT, risk_level TEXT, priority TEXT, confidence REAL, classified_at TIMESTAMP,
			FOREIGN KEY(message_id) REFERENCES messages(id),
			FOREIGN KEY(chat_jid) REFERENCES chats(jid)
		);
	`)
	if err != nil {
		t.Fatal(err)
	}
	if err := migrateMessageClassificationForeignKey(db); err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO chats(jid) VALUES ('chat'); INSERT INTO messages(id, chat_jid) VALUES ('message', 'chat')`); err != nil {
		t.Fatalf("message insert remains blocked after migration: %v", err)
	}
	if _, err := db.Exec(`INSERT INTO message_classification(message_id, chat_jid, sender) VALUES ('message', 'chat', 'sender')`); err != nil {
		t.Fatalf("classification insert failed after migration: %v", err)
	}
	var violations int
	rows, err := db.Query(`PRAGMA foreign_key_check`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	for rows.Next() {
		violations++
	}
	if violations != 0 {
		t.Fatalf("foreign key violations after migration: %d", violations)
	}
}

func newOutboundPersistenceTestStore(t *testing.T, name string) *MessageStore {
	t.Helper()
	db, err := sql.Open(sqliteDriverName, sqliteMemoryDSN(name, true))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	_, err = db.Exec(`
		CREATE TABLE chats(jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
		CREATE TABLE messages(
			id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, is_from_me BOOLEAN,
			media_type TEXT, filename TEXT, url TEXT, media_key BLOB, file_sha256 BLOB, file_enc_sha256 BLOB,
			file_length INTEGER, edited_at TIMESTAMP, deleted_at TIMESTAMP,
			message_kind TEXT NOT NULL DEFAULT '', structured_data TEXT NOT NULL DEFAULT '{}',
			quoted_message_id TEXT NOT NULL DEFAULT '', quoted_sender_jid TEXT NOT NULL DEFAULT '',
			is_forwarded BOOLEAN NOT NULL DEFAULT 0, forwarding_score INTEGER NOT NULL DEFAULT 0,
			PRIMARY KEY(id, chat_jid), FOREIGN KEY(chat_jid) REFERENCES chats(jid)
		);
		CREATE TABLE bridge_operations(
			idempotency_key TEXT PRIMARY KEY, operation TEXT NOT NULL, status TEXT NOT NULL,
			result_message TEXT, whatsapp_message_id TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
			updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
		);
		CREATE TABLE message_events(
			id INTEGER PRIMARY KEY AUTOINCREMENT, event_kind TEXT, target_message_id TEXT, chat_jid TEXT,
			actor_jid TEXT DEFAULT '', value TEXT DEFAULT '', source_message_id TEXT DEFAULT '', occurred_at TIMESTAMP,
			UNIQUE(event_kind, target_message_id, chat_jid, actor_jid, source_message_id)
		);
		CREATE TABLE message_reactions(
			target_message_id TEXT, chat_jid TEXT, actor_jid TEXT, emoji TEXT, updated_at TIMESTAMP,
			PRIMARY KEY(target_message_id, chat_jid, actor_jid)
		);
		CREATE TABLE agent_events(
			sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_kind TEXT, message_id TEXT, chat_jid TEXT,
			actor_jid TEXT DEFAULT '', occurred_at TIMESTAMP, dedupe_key TEXT UNIQUE
		);
	`)
	if err != nil {
		t.Fatal(err)
	}
	return &MessageStore{db: db}
}

func TestFinishSentBridgeMessageAtomicallyPersistsTypedReply(t *testing.T) {
	store := newOutboundPersistenceTestStore(t, "outbound-sent")
	if _, _, reserved, err := store.reserveBridgeOperation("reply-1", "reply_message"); err != nil || !reserved {
		t.Fatalf("reserve failed: reserved=%t err=%v", reserved, err)
	}
	sentAt := time.Unix(1_700_000_000, 0)
	message := &waProto.Message{ExtendedTextMessage: &waProto.ExtendedTextMessage{
		Text: proto.String("answer"),
		ContextInfo: &waProto.ContextInfo{
			StanzaID: proto.String("quoted-1"), Participant: proto.String("friend@s.whatsapp.net"),
			QuotedMessage: &waProto.Message{Conversation: proto.String("question")},
		},
	}}
	if err := store.finishSentBridgeMessage("reply-1", "Reply sent", "sent-1", "chat@s.whatsapp.net", "owner", message, sentAt); err != nil {
		t.Fatal(err)
	}
	var content, kind, quotedID, status, operationMessageID string
	var fromMe bool
	if err := store.db.QueryRow(`SELECT content, message_kind, quoted_message_id, is_from_me FROM messages WHERE id='sent-1' AND chat_jid='chat@s.whatsapp.net'`).Scan(&content, &kind, &quotedID, &fromMe); err != nil {
		t.Fatal(err)
	}
	if err := store.db.QueryRow(`SELECT status, whatsapp_message_id FROM bridge_operations WHERE idempotency_key='reply-1'`).Scan(&status, &operationMessageID); err != nil {
		t.Fatal(err)
	}
	var eventCount int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE message_id='sent-1' AND event_kind='message'`).Scan(&eventCount)
	if content != "answer" || kind != "reply" || quotedID != "quoted-1" || !fromMe || status != "sent" || operationMessageID != "sent-1" || eventCount != 1 {
		t.Fatalf("outbound transaction incomplete: content=%q kind=%q quoted=%q fromMe=%t status=%q operationID=%q events=%d", content, kind, quotedID, fromMe, status, operationMessageID, eventCount)
	}
	// History replay must remain harmless and must not duplicate the agent cursor.
	semantics := extractMessageSemantics(message)
	if err := store.StoreMessage("sent-1", "chat@s.whatsapp.net", "owner", "answer", sentAt, true, "", "", "", nil, nil, nil, 0, semantics, true); err != nil {
		t.Fatal(err)
	}
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE message_id='sent-1' AND event_kind='message'`).Scan(&eventCount)
	if eventCount != 1 {
		t.Fatalf("history replay duplicated outbound agent event: %d", eventCount)
	}
}

func TestReservedMessageIdentityReconcilesAfterObservedOutboundReplay(t *testing.T) {
	store := newOutboundPersistenceTestStore(t, "outbound-crash-recovery")
	status, _, reserved, err := store.reserveBridgeOperationWithMessageID("send-1", "send-fingerprint", "reserved-message-1")
	if err != nil || !reserved || status != "pending" {
		t.Fatalf("message identity reservation failed: status=%q reserved=%t err=%v", status, reserved, err)
	}
	var storedMessageID string
	if err := store.db.QueryRow(`SELECT whatsapp_message_id FROM bridge_operations WHERE idempotency_key='send-1'`).Scan(&storedMessageID); err != nil || storedMessageID != "reserved-message-1" {
		t.Fatalf("reserved message ID was not durable: id=%q err=%v", storedMessageID, err)
	}
	if _, err := store.db.Exec(`INSERT INTO chats(jid, name, last_message_time) VALUES ('chat@s.whatsapp.net', '', CURRENT_TIMESTAMP)`); err != nil {
		t.Fatal(err)
	}
	semantics := extractMessageSemantics(&waProto.Message{Conversation: proto.String("observed after restart")})
	if err := store.StoreMessage("reserved-message-1", "chat@s.whatsapp.net", "owner", "observed after restart", time.Now(), true, "", "", "", nil, nil, nil, 0, semantics, true); err != nil {
		t.Fatal(err)
	}
	var resultMessage string
	if err := store.db.QueryRow(`SELECT status, result_message FROM bridge_operations WHERE idempotency_key='send-1'`).Scan(&status, &resultMessage); err != nil {
		t.Fatal(err)
	}
	if status != "sent" || resultMessage != "Reconciled from observed WhatsApp message" {
		t.Fatalf("observed outbound message did not reconcile pending operation: status=%q result=%q", status, resultMessage)
	}
}

func TestFinishSentBridgeMessageRollsBackWhenOperationIsNotPending(t *testing.T) {
	store := newOutboundPersistenceTestStore(t, "outbound-rollback")
	_, err := store.db.Exec(`INSERT INTO bridge_operations(idempotency_key, operation, status) VALUES ('done-1', 'send_message', 'sent')`)
	if err != nil {
		t.Fatal(err)
	}
	err = store.finishSentBridgeMessage("done-1", "sent", "message-1", "chat@s.whatsapp.net", "owner", &waProto.Message{Conversation: proto.String("must rollback")}, time.Now())
	if err == nil {
		t.Fatal("non-pending operation was accepted")
	}
	var messages, chats, events int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM messages`).Scan(&messages)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM chats`).Scan(&chats)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events`).Scan(&events)
	if messages != 0 || chats != 0 || events != 0 {
		t.Fatalf("failed transaction leaked state: messages=%d chats=%d events=%d", messages, chats, events)
	}
}

func TestFinishEditedBridgeMessageUpdatesTimelineAndAuditAtomically(t *testing.T) {
	store := newOutboundPersistenceTestStore(t, "outbound-edit")
	_, err := store.db.Exec(`
		INSERT INTO chats(jid, name, last_message_time) VALUES ('chat@s.whatsapp.net', '', CURRENT_TIMESTAMP);
		INSERT INTO messages(id, chat_jid, sender, content, timestamp, is_from_me) VALUES ('message-1', 'chat@s.whatsapp.net', 'owner', 'before', CURRENT_TIMESTAMP, 1);
		INSERT INTO bridge_operations(idempotency_key, operation, status) VALUES ('edit-1', 'edit_message', 'pending');
	`)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.finishEditedBridgeMessage("edit-1", "message-1", "chat@s.whatsapp.net", "owner@s.whatsapp.net", "after", "edit-stanza-1", time.Now()); err != nil {
		t.Fatal(err)
	}
	var content, status string
	var editedAt sql.NullTime
	_ = store.db.QueryRow(`SELECT content, edited_at FROM messages WHERE id='message-1'`).Scan(&content, &editedAt)
	_ = store.db.QueryRow(`SELECT status FROM bridge_operations WHERE idempotency_key='edit-1'`).Scan(&status)
	var messageEvents, agentEvents int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM message_events WHERE event_kind='edit' AND target_message_id='message-1' AND value='after'`).Scan(&messageEvents)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE event_kind='edit' AND message_id='message-1'`).Scan(&agentEvents)
	if content != "after" || !editedAt.Valid || status != "sent" || messageEvents != 1 || agentEvents != 1 {
		t.Fatalf("edit transaction incomplete: content=%q edited=%t status=%q messageEvents=%d agentEvents=%d", content, editedAt.Valid, status, messageEvents, agentEvents)
	}
	dedupe := "mutation:edit:chat@s.whatsapp.net:message-1:owner@s.whatsapp.net:edit-stanza-1"
	tx, err := store.db.Begin()
	if err != nil {
		t.Fatal(err)
	}
	if err := recordAgentEvent(tx, "edit", "message-1", "chat@s.whatsapp.net", "owner@s.whatsapp.net", time.Now(), dedupe); err != nil {
		t.Fatal(err)
	}
	if err := tx.Commit(); err != nil {
		t.Fatal(err)
	}
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE dedupe_key=?`, dedupe).Scan(&agentEvents)
	if agentEvents != 1 {
		t.Fatalf("edit echo duplicated agent event: %d", agentEvents)
	}
}

func TestFinishReactionBridgeMessageUpdatesCurrentStateAndDedupesEcho(t *testing.T) {
	store := newOutboundPersistenceTestStore(t, "outbound-reaction")
	_, err := store.db.Exec(`
		INSERT INTO chats(jid, name, last_message_time) VALUES ('chat@s.whatsapp.net', '', CURRENT_TIMESTAMP);
		INSERT INTO messages(id, chat_jid, sender, content, timestamp, is_from_me) VALUES ('message-1', 'chat@s.whatsapp.net', 'friend', 'hello', CURRENT_TIMESTAMP, 0);
		INSERT INTO bridge_operations(idempotency_key, operation, status) VALUES ('reaction-1', 'react_message', 'pending');
	`)
	if err != nil {
		t.Fatal(err)
	}
	actor := "owner@s.whatsapp.net"
	if err := store.finishReactionBridgeMessage("reaction-1", "message-1", "chat@s.whatsapp.net", actor, "🙏", "reaction-stanza-1", time.Now()); err != nil {
		t.Fatal(err)
	}
	var emoji, status string
	_ = store.db.QueryRow(`SELECT emoji FROM message_reactions WHERE target_message_id='message-1' AND actor_jid=?`, actor).Scan(&emoji)
	_ = store.db.QueryRow(`SELECT status FROM bridge_operations WHERE idempotency_key='reaction-1'`).Scan(&status)
	var messageEvents, agentEvents int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM message_events WHERE event_kind='reaction' AND source_message_id='reaction-stanza-1'`).Scan(&messageEvents)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE dedupe_key=?`, "mutation:reaction:chat@s.whatsapp.net:message-1:"+actor+":reaction-stanza-1").Scan(&agentEvents)
	if emoji != "🙏" || status != "sent" || messageEvents != 1 || agentEvents != 1 {
		t.Fatalf("reaction transaction incomplete: emoji=%q status=%q messageEvents=%d agentEvents=%d", emoji, status, messageEvents, agentEvents)
	}
	// The later protocol echo uses the same immutable source identity and must
	// not create a second agent event.
	tx, err := store.db.Begin()
	if err != nil {
		t.Fatal(err)
	}
	dedupe := "mutation:reaction:chat@s.whatsapp.net:message-1:" + actor + ":reaction-stanza-1"
	if err := recordAgentEvent(tx, "reaction", "message-1", "chat@s.whatsapp.net", actor, time.Now(), dedupe); err != nil {
		t.Fatal(err)
	}
	if err := tx.Commit(); err != nil {
		t.Fatal(err)
	}
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE dedupe_key=?`, dedupe).Scan(&agentEvents)
	if agentEvents != 1 {
		t.Fatalf("reaction echo duplicated agent event: %d", agentEvents)
	}
}

func TestFinishRevokedBridgeMessageUpdatesTimelineAndRollsBackSafely(t *testing.T) {
	store := newOutboundPersistenceTestStore(t, "outbound-revoke")
	_, err := store.db.Exec(`
		INSERT INTO chats(jid, name, last_message_time) VALUES ('chat@s.whatsapp.net', '', CURRENT_TIMESTAMP);
		INSERT INTO messages(id, chat_jid, sender, content, timestamp, is_from_me) VALUES ('message-1', 'chat@s.whatsapp.net', 'owner', 'sent', CURRENT_TIMESTAMP, 1);
		INSERT INTO bridge_operations(idempotency_key, operation, status) VALUES ('revoke-1', 'revoke_message', 'pending');
	`)
	if err != nil {
		t.Fatal(err)
	}
	actor := "owner@s.whatsapp.net"
	if err := store.finishRevokedBridgeMessage("revoke-1", "message-1", "chat@s.whatsapp.net", actor, "revoke-stanza-1", time.Now()); err != nil {
		t.Fatal(err)
	}
	var deletedAt sql.NullTime
	var status, operationMessageID string
	_ = store.db.QueryRow(`SELECT deleted_at FROM messages WHERE id='message-1'`).Scan(&deletedAt)
	_ = store.db.QueryRow(`SELECT status, whatsapp_message_id FROM bridge_operations WHERE idempotency_key='revoke-1'`).Scan(&status, &operationMessageID)
	var messageEvents, agentEvents int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM message_events WHERE event_kind='revoke' AND source_message_id='revoke-stanza-1'`).Scan(&messageEvents)
	dedupe := "mutation:revoke:chat@s.whatsapp.net:message-1:" + actor + ":revoke-stanza-1"
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM agent_events WHERE dedupe_key=?`, dedupe).Scan(&agentEvents)
	if !deletedAt.Valid || status != "sent" || operationMessageID != "revoke-stanza-1" || messageEvents != 1 || agentEvents != 1 {
		t.Fatalf("revoke transaction incomplete: deleted=%t status=%q operationID=%q messageEvents=%d agentEvents=%d", deletedAt.Valid, status, operationMessageID, messageEvents, agentEvents)
	}
}

func TestAnalyzeOggOpusHandlesTruncatedPagesAndShortHeaders(t *testing.T) {
	// Missing OggS header must fail cleanly.
	if _, _, err := analyzeOggOpus([]byte("not-ogg")); err == nil {
		t.Fatal("expected error for non-Ogg input")
	}

	// Page claiming 1 segment of 255 bytes when data ends right after the segment table.
	truncatedPage := make([]byte, 29)
	copy(truncatedPage[0:4], "OggS")
	truncatedPage[26] = 1
	truncatedPage[27] = 255
	duration, waveform, err := analyzeOggOpus(truncatedPage)
	if err != nil || duration < 1 || len(waveform) == 0 {
		t.Fatalf("truncated Ogg page failed unexpectedly: duration=%d len=%d err=%v", duration, len(waveform), err)
	}

	// Page with OpusHead marker where header ends after +12 bytes (between +12 and +16).
	shortOpusHead := make([]byte, 27+1+22)
	copy(shortOpusHead[0:4], "OggS")
	shortOpusHead[26] = 1
	shortOpusHead[27] = 22
	copy(shortOpusHead[28:], "OpusHead123456789012")
	duration, waveform, err = analyzeOggOpus(shortOpusHead)
	if err != nil || duration < 1 || len(waveform) == 0 {
		t.Fatalf("short OpusHead header failed unexpectedly: duration=%d len=%d err=%v", duration, len(waveform), err)
	}
}

func TestWaitForAuthenticatedSession(t *testing.T) {
	// Transitions through an initial disconnected/515 state to ready once Connected fires.
	var ready atomic.Bool
	authConnected := make(chan struct{}, 1)
	fatalExit := make(chan string, 1)
	go func() {
		time.Sleep(40 * time.Millisecond)
		ready.Store(true)
		authConnected <- struct{}{}
	}()
	if err := waitForAuthenticatedSession(ready.Load, authConnected, fatalExit, 2*time.Second); err != nil {
		t.Fatalf("expected session to authenticate across 515 reconnect, got %v", err)
	}

	// Fails fast when a fatal logout occurs before authentication completes.
	authConnected = make(chan struct{}, 1)
	fatalExit = make(chan string, 1)
	fatalExit <- "logged out"
	if err := waitForAuthenticatedSession(func() bool { return false }, authConnected, fatalExit, 2*time.Second); err == nil {
		t.Fatal("expected error when fatalExit fires during authentication wait")
	}

	// Times out cleanly if neither readiness nor fatalExit occurs within deadline.
	if err := waitForAuthenticatedSession(func() bool { return false }, make(chan struct{}, 1), make(chan string, 1), 150*time.Millisecond); err == nil {
		t.Fatal("expected timeout error when session never authenticates")
	}
}

func TestShouldRenewQRBatch(t *testing.T) {
	now := time.Now()
	if !shouldRenewQRBatch(errQRBatchExpired, true, "", now, now.Add(2*time.Minute)) {
		t.Fatal("expected web QR batch expiration before deadline to renew")
	}
	if shouldRenewQRBatch(errQRBatchExpired, true, "", now, now.Add(2*time.Second)) {
		t.Fatal("expected batch expiration inside final 5s margin not to renew")
	}
	if shouldRenewQRBatch(errQRBatchExpired, false, "", now, now.Add(2*time.Minute)) {
		t.Fatal("expected non-web pairing not to auto-renew QR batches")
	}
	if shouldRenewQRBatch(errors.New("outdated"), true, "", now, now.Add(2*time.Minute)) {
		t.Fatal("expected non-timeout errors not to renew QR batches")
	}
}

func TestClassifyWrappedMediaAndLogoutLedger(t *testing.T) {
	wrapped410 := fmt.Errorf("failed to download media: %w", whatsmeow.ErrMediaDownloadFailedWith410)
	if code, _, retryable := classifyMediaDownloadError(wrapped410); code != "media_expired_or_unavailable" || retryable {
		t.Fatalf("unexpected wrapped 410 classification: code=%s retryable=%v", code, retryable)
	}
	wrapped403 := fmt.Errorf("failed to download media: %w", whatsmeow.ErrMediaDownloadFailedWith403)
	if code, _, retryable := classifyMediaDownloadError(wrapped403); code != "media_access_denied" || retryable {
		t.Fatalf("unexpected wrapped 403 classification: code=%s retryable=%v", code, retryable)
	}
	wrappedDeadline := fmt.Errorf("failed to download media: %w", context.DeadlineExceeded)
	if code, _, retryable := classifyMediaDownloadError(wrappedDeadline); code != "media_download_interrupted" || !retryable {
		t.Fatalf("unexpected wrapped deadline classification: code=%s retryable=%v", code, retryable)
	}
	wrappedDisconnected := fmt.Errorf("failed to download media: %w", whatsmeow.ErrNotConnected)
	if code, _, retryable := classifyMediaDownloadError(wrappedDisconnected); code != "media_bridge_not_connected" || !retryable {
		t.Fatalf("unexpected wrapped not-connected classification: code=%s retryable=%v", code, retryable)
	}

	store, err := NewMessageStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("failed to create test store: %v", err)
	}
	defer store.Close()
	if isLatestBridgeEventLoggedOut(store.db) {
		t.Fatal("fresh store should not report logged_out")
	}
	_ = store.recordBridgeEvent("logged_out", "on_connect=false reason=401")
	if !isLatestBridgeEventLoggedOut(store.db) {
		t.Fatal("expected logged_out event to mark session logged out")
	}
	_ = store.recordBridgeEvent("connected", "")
	if isLatestBridgeEventLoggedOut(store.db) {
		t.Fatal("subsequent connected event should clear logged_out state")
	}
}

func TestRequestIQContextAndBridgeEventRetention(t *testing.T) {
	parentCtx, parentCancel := context.WithCancel(context.Background())
	req, err := http.NewRequestWithContext(parentCtx, http.MethodGet, "http://127.0.0.1/api/groups", nil)
	if err != nil {
		t.Fatalf("failed to create request: %v", err)
	}
	ctx, cancel := requestIQContext(req, 5*time.Second)
	defer cancel()
	if _, ok := ctx.Deadline(); !ok {
		t.Fatal("expected bounded deadline on requestIQContext")
	}
	parentCancel()
	select {
	case <-ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("expected requestIQContext to cancel when HTTP request context cancels")
	}

	nilCtx, nilCancel := requestIQContext(nil, 2*time.Second)
	defer nilCancel()
	if _, ok := nilCtx.Deadline(); !ok {
		t.Fatal("expected deadline even when request is nil")
	}

	t.Setenv("BOB_WHATSAPP_IQ_TIMEOUT_SECONDS", "45")
	if got := iqReadTimeout(); got != 45*time.Second {
		t.Fatalf("expected configurable iqReadTimeout=45s, got %s", got)
	}
	t.Setenv("BOB_WHATSAPP_DOWNLOAD_TIMEOUT_SECONDS", "999")
	if got := mediaDownloadTimeout(); got != 300*time.Second {
		t.Fatalf("expected clamped mediaDownloadTimeout=300s, got %s", got)
	}

	store, err := NewMessageStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("failed to create test store: %v", err)
	}
	defer store.Close()

	tx, err := store.db.Begin()
	if err != nil {
		t.Fatalf("begin tx: %v", err)
	}
	stmt, err := tx.Prepare(`INSERT INTO bridge_events(event_type, detail) VALUES (?, ?)`)
	if err != nil {
		t.Fatalf("prepare insert: %v", err)
	}
	for i := 0; i < 10025; i++ {
		if _, err := stmt.Exec("reconnect", "bulk-seed"); err != nil {
			t.Fatalf("seed row %d: %v", i, err)
		}
	}
	_ = stmt.Close()
	if err := tx.Commit(); err != nil {
		t.Fatalf("commit seed rows: %v", err)
	}

	if err := store.recordBridgeEvent("connected", "after-prune"); err != nil {
		t.Fatalf("recordBridgeEvent failed: %v", err)
	}
	var count int
	if err := store.db.QueryRow(`SELECT COUNT(*) FROM bridge_events`).Scan(&count); err != nil {
		t.Fatalf("count bridge_events: %v", err)
	}
	if count != 10000 {
		t.Fatalf("expected bridge_events pruned to 10000 rows, got %d", count)
	}

	oldTime := time.Now().UTC().Add(-200 * 24 * time.Hour)
	_, err = store.db.Exec(
		`INSERT INTO bridge_operations(idempotency_key, operation, status, updated_at) VALUES
		 ('old-sent', 'send', 'sent', ?),
		 ('old-pending', 'send', 'pending', ?)`,
		oldTime, oldTime,
	)
	if err != nil {
		t.Fatalf("seed bridge_operations failed: %v", err)
	}

	checkpointAndOptimizeStore(store.db)
	var oldSentCount, oldPendingCount int
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM bridge_operations WHERE idempotency_key = 'old-sent'`).Scan(&oldSentCount)
	_ = store.db.QueryRow(`SELECT COUNT(*) FROM bridge_operations WHERE idempotency_key = 'old-pending'`).Scan(&oldPendingCount)
	if oldSentCount != 0 || oldPendingCount != 1 {
		t.Fatalf("expected aged terminal op pruned and pending preserved, got sent=%d pending=%d", oldSentCount, oldPendingCount)
	}

	stop := make(chan struct{})
	done := make(chan struct{})
	go func() {
		startPeriodicStoreMaintenance(stop, 10*time.Millisecond, store.db, nil)
		close(done)
	}()
	time.Sleep(25 * time.Millisecond)
	close(stop)
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("periodic store maintenance did not exit cleanly")
	}
}

func TestGetMediaInfoNullableColumnsAndDirectPathCheck(t *testing.T) {
	store, err := NewMessageStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer store.Close()

	chat := "15550007777@s.whatsapp.net"
	if err := store.StoreChat(chat, "DirectPath Chat", time.Now().UTC()); err != nil {
		t.Fatalf("StoreChat failed: %v", err)
	}
	_, err = store.db.Exec(
		`INSERT INTO messages(id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, url, direct_path, media_key, file_sha256, file_enc_sha256, file_length)
		 VALUES (?, ?, ?, '', CURRENT_TIMESTAMP, 0, 'audio', NULL, NULL, ?, ?, ?, ?, ?)`,
		"null-url-media-1", chat, chat, "/v/t62.7117-24/recovered", []byte("1234"), []byte("abcd"), []byte("efgh"), 42,
	)
	if err != nil {
		t.Fatalf("insert media row failed: %v", err)
	}

	mType, fname, rawURL, mKey, sha, encSHA, flen, err := store.GetMediaInfo("null-url-media-1", chat)
	if err != nil {
		t.Fatalf("GetMediaInfo with NULL url/filename failed: %v", err)
	}
	if mType != "audio" || fname != "" || rawURL != "" || len(mKey) != 4 || len(sha) != 4 || len(encSHA) != 4 || flen != 42 {
		t.Fatalf("unexpected GetMediaInfo result: %q %q %q len=%d flen=%d", mType, fname, rawURL, len(mKey), flen)
	}

	// DirectPath populated without url must pass locator validation and fail on unconnected client rather than incomplete metadata.
	_, _, _, _, dlErr := downloadMedia(context.Background(), nil, store, "null-url-media-1", chat)
	if !errors.Is(dlErr, whatsmeow.ErrNotConnected) {
		t.Fatalf("expected ErrNotConnected for direct_path-only download with nil client, got: %v", dlErr)
	}

	wrappedAudio := &waProto.Message{
		EphemeralMessage: &waProto.FutureProofMessage{
			Message: &waProto.Message{
				AudioMessage: &waProto.AudioMessage{
					DirectPath: proto.String("/v/t62.7117-24/ephemeral-voice.ogg"),
				},
			},
		},
	}
	if dp := extractMediaDirectPath(wrappedAudio); dp != "/v/t62.7117-24/ephemeral-voice.ogg" {
		t.Fatalf("expected unwrapped direct_path, got %q", dp)
	}
	if err := store.StoreMessage("dp-ingest-1", chat, chat, "", time.Now().UTC(), false, "audio", "voice.ogg", "", []byte("k"), []byte("s"), []byte("e"), 10, MessageSemantics{}, false); err != nil {
		t.Fatalf("StoreMessage dp-ingest-1 failed: %v", err)
	}
	storeMessageDirectPath(store.db, "dp-ingest-1", chat, extractMediaDirectPath(wrappedAudio))
	var storedDP string
	if err := store.db.QueryRow(`SELECT direct_path FROM messages WHERE id = 'dp-ingest-1' AND chat_jid = ?`, chat).Scan(&storedDP); err != nil || storedDP != "/v/t62.7117-24/ephemeral-voice.ogg" {
		t.Fatalf("expected persisted direct_path, got %q err=%v", storedDP, err)
	}

	// Captionless/imported media rows with SQL NULL sender/content must not break messageIdentity or GetMessages.
	if _, err := store.db.Exec(
		`INSERT INTO messages(id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename)
		 VALUES ('null-ident-1', ?, NULL, NULL, '2026-12-15 11:00:00', 0, 'image', NULL)`,
		chat,
	); err != nil {
		t.Fatalf("insert null-ident-1 failed: %v", err)
	}
	idSender, idContent, idFromMe, idDeleted, idErr := store.messageIdentity("null-ident-1", chat)
	if idErr != nil || idSender != "" || idContent != "" || idFromMe || idDeleted {
		t.Fatalf("expected clean null-safe messageIdentity, got sender=%q content=%q fromMe=%v deleted=%v err=%v", idSender, idContent, idFromMe, idDeleted, idErr)
	}
	msgsOut, gmErr := store.GetMessages(chat, 10)
	if gmErr != nil || len(msgsOut) < 2 {
		t.Fatalf("expected null-safe GetMessages to succeed, got len=%d err=%v", len(msgsOut), gmErr)
	}
}
