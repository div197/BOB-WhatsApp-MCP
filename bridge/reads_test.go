package main

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"go.mau.fi/whatsmeow"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	waCommon "go.mau.fi/whatsmeow/proto/waCommon"
	waHistorySync "go.mau.fi/whatsmeow/proto/waHistorySync"
	waWeb "go.mau.fi/whatsmeow/proto/waWeb"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	events "go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

func TestBridgeCLIAndUDSFlags(t *testing.T) {
	cfg, err := parseBridgeConfig([]string{"--version", "--uds", "/tmp/bob-bridge.sock"}, func(string) string { return "" })
	if err != nil {
		t.Fatalf("parseBridgeConfig --version failed: %v", err)
	}
	if !cfg.showVersion || cfg.udsPath != "/tmp/bob-bridge.sock" {
		t.Fatalf("unexpected parsed config: %+v", cfg)
	}

	helpCfg, err := parseBridgeConfig([]string{"-h", "--print-config"}, func(key string) string {
		if key == "BOB_WHATSAPP_BRIDGE_UDS" {
			return "/var/run/bob.sock"
		}
		return ""
	})
	if err != nil {
		t.Fatalf("parseBridgeConfig -h failed: %v", err)
	}
	if !helpCfg.showHelp || !helpCfg.printConfig || helpCfg.udsPath != "/var/run/bob.sock" {
		t.Fatalf("unexpected help/env config: %+v", helpCfg)
	}

	dir := t.TempDir()
	runtimePath := filepath.Join(dir, "bridge.runtime.json")
	udsPath := filepath.Join(dir, "bridge.sock")
	if err := writeRuntimeFileWithUDS(runtimePath, "127.0.0.1:41234", filepath.Join(dir, "store"), udsPath); err != nil {
		t.Fatalf("writeRuntimeFileWithUDS failed: %v", err)
	}
	raw, err := os.ReadFile(runtimePath)
	if err != nil {
		t.Fatalf("read runtime file failed: %v", err)
	}
	var payload map[string]interface{}
	if err := json.Unmarshal(raw, &payload); err != nil {
		t.Fatalf("unmarshal runtime file failed: %v", err)
	}
	if payload["uds_path"] == "" || payload["bridge_version"] != bridgeVersion {
		t.Fatalf("unexpected runtime payload: %#v", payload)
	}
}

func TestIdentityGraphAndProtocolHealth(t *testing.T) {
	storeDir := t.TempDir()
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	pnJID := types.JID{User: "15551230001", Server: types.DefaultUserServer}
	lidJID := types.JID{User: "778899001122", Server: types.HiddenUserServer}
	if err := ms.StoreChat(pnJID.String(), "Priya Sharma", time.Now().UTC()); err != nil {
		t.Fatalf("StoreChat failed: %v", err)
	}
	ms.recordMessageSourceIdentities(false, false, pnJID, pnJID, lidJID, lidJID, pnJID, types.EmptyJID, "Priya")
	if err := ms.upsertContactIdentity(pnJID.String(), "@priya.sharma", "username", "Priya Sharma"); err != nil {
		t.Fatalf("upsertContactIdentity username failed: %v", err)
	}

	resolvedByLID, err := resolveContactIdentities(ms.db, lidJID.String())
	if err != nil || resolvedByLID["canonical_jid"] != pnJID.String() {
		t.Fatalf("expected LID to resolve to %s, got %#v (err=%v)", pnJID.String(), resolvedByLID, err)
	}
	resolvedByUsername, err := resolveContactIdentities(ms.db, "@priya.sharma")
	if err != nil || resolvedByUsername["canonical_jid"] != pnJID.String() {
		t.Fatalf("expected @username to resolve to %s, got %#v (err=%v)", pnJID.String(), resolvedByUsername, err)
	}
	resolvedByDigits, err := resolveContactIdentities(ms.db, "15551230001")
	if err != nil || resolvedByDigits["canonical_jid"] != pnJID.String() {
		t.Fatalf("expected digits to resolve to %s, got %#v (err=%v)", pnJID.String(), resolvedByDigits, err)
	}

	if err := ms.recordBridgeEvent("client_outdated", "protocol too old"); err != nil {
		t.Fatalf("recordBridgeEvent failed: %v", err)
	}
	protoHealth := whatsmeowProtocolHealth(ms)
	if needsUpgrade, _ := protoHealth["needs_upgrade"].(bool); !needsUpgrade {
		t.Fatalf("expected needs_upgrade=true after client_outdated event, got %#v", protoHealth)
	}
}

func TestBridgeReadAPIEndpointsAndUDS(t *testing.T) {
	storeDir := t.TempDir()
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	baseTime := time.Date(2026, 5, 1, 10, 0, 0, 0, time.UTC)
	chatJID := "15550009999@s.whatsapp.net"
	lidAlias := "9988776655@lid"
	groupJID := "120363000111222@g.us"

	if err := ms.StoreChat(chatJID, "Aarav Patel", baseTime.Add(5*time.Minute)); err != nil {
		t.Fatalf("StoreChat failed: %v", err)
	}
	if err := ms.StoreChat(groupJID, "Engineering Guild", baseTime.Add(6*time.Minute)); err != nil {
		t.Fatalf("StoreChat group failed: %v", err)
	}
	if err := ms.upsertContactIdentity(chatJID, lidAlias, "lid", "Aarav Patel"); err != nil {
		t.Fatalf("upsertContactIdentity failed: %v", err)
	}
	if err := ms.upsertContactIdentity(chatJID, "@aarav", "username", "Aarav Patel"); err != nil {
		t.Fatalf("upsertContactIdentity username failed: %v", err)
	}

	for idx, body := range []string{"First synthetic message", "Quarterly invoice follow-up", "Confirmed receipt"} {
		err := ms.StoreMessage(
			"msg-"+string(rune('1'+idx)),
			chatJID,
			"15550009999",
			body,
			baseTime.Add(time.Duration(idx)*time.Minute),
			idx%2 == 1,
			"", "", "", nil, nil, nil, 0,
			MessageSemantics{Kind: "text"},
			true,
		)
		if err != nil {
			t.Fatalf("StoreMessage failed: %v", err)
		}
	}
	pollMeta := MessageSemantics{
		Kind:        "poll",
		PayloadJSON: `{"question":"Launch window?","selectable_count":1,"options":["Friday","Monday"]}`,
	}
	if err := ms.StoreMessage("poll-1", groupJID, "15550009999", "Launch window?", baseTime.Add(4*time.Minute), true, "", "", "", nil, nil, nil, 0, pollMeta, true); err != nil {
		t.Fatalf("StoreMessage poll failed: %v", err)
	}
	voteMeta := MessageSemantics{
		Kind:        "poll_vote",
		PayloadJSON: `{"poll_message_id":"poll-1","decrypted":true,"selected_options":["Friday"]}`,
	}
	if err := ms.StoreMessage("vote-1", groupJID, "15550009999", "Voted Friday", baseTime.Add(5*time.Minute), false, "", "", "", nil, nil, nil, 0, voteMeta, true); err != nil {
		t.Fatalf("StoreMessage vote failed: %v", err)
	}

	container, err := sqlstore.New(t.Context(), sqliteDriverName, sqliteMemoryDSN("reads_test", true), waLog.Noop)
	if err != nil {
		t.Fatalf("sqlstore.New failed: %v", err)
	}
	defer container.Close()
	client := whatsmeow.NewClient(container.NewDevice(), waLog.Noop)

	const token = "synthetic-reads-token"
	udsPath := filepath.Join(t.TempDir(), "b.sock")
	if len(udsPath) > 95 {
		udsPath = ""
	}
	server, _, err := startRESTServerWithUDS(client, ms, 0, token, udsPath)
	if err != nil {
		t.Fatalf("startRESTServerWithUDS failed: %v", err)
	}
	defer server.Close()
	defer removeUDSSocketFile(udsPath)

	doGet := func(httpClient *http.Client, baseURL, path string) (*http.Response, map[string]interface{}) {
		req, _ := http.NewRequest(http.MethodGet, baseURL+path, nil)
		req.Header.Set("X-BOB-Bridge-Token", token)
		resp, reqErr := httpClient.Do(req)
		if reqErr != nil {
			t.Fatalf("GET %s failed: %v", path, reqErr)
		}
		defer resp.Body.Close()
		var body map[string]interface{}
		_ = json.NewDecoder(resp.Body).Decode(&body)
		return resp, body
	}

	tcpClient := &http.Client{Timeout: 5 * time.Second}
	baseTCP := "http://" + server.Addr

	// Unauthenticated /api/reads/* must return 401
	unauth, err := tcpClient.Get(baseTCP + "/api/reads/health")
	if err != nil {
		t.Fatalf("unauth GET failed: %v", err)
	}
	unauth.Body.Close()
	if unauth.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 on unauth /api/reads/health, got %d", unauth.StatusCode)
	}

	resp, health := doGet(tcpClient, baseTCP, "/api/reads/health")
	if resp.StatusCode != http.StatusOK || health["success"] != true {
		t.Fatalf("unexpected health response (%d): %#v", resp.StatusCode, health)
	}

	resp, chats := doGet(tcpClient, baseTCP, "/api/reads/chats?limit=10")
	if resp.StatusCode != http.StatusOK || len(chats["chats"].([]interface{})) < 2 {
		t.Fatalf("unexpected chats response: %#v", chats)
	}

	resp, chat := doGet(tcpClient, baseTCP, "/api/reads/chat?chat_jid="+chatJID)
	if resp.StatusCode != http.StatusOK || chat["chat"].(map[string]interface{})["name"] != "Aarav Patel" {
		t.Fatalf("unexpected chat response: %#v", chat)
	}

	resp, direct := doGet(tcpClient, baseTCP, "/api/reads/direct-chat?sender_phone_number="+lidAlias)
	if resp.StatusCode != http.StatusOK || direct["chat"].(map[string]interface{})["jid"] != chatJID {
		t.Fatalf("expected direct-chat via LID alias to resolve %s, got %#v", chatJID, direct)
	}

	resp, contacts := doGet(tcpClient, baseTCP, "/api/reads/contacts/search?query=aarav")
	if resp.StatusCode != http.StatusOK || len(contacts["contacts"].([]interface{})) == 0 {
		t.Fatalf("expected contacts search hit for @aarav, got %#v", contacts)
	}

	resp, contactChats := doGet(tcpClient, baseTCP, "/api/reads/contact-chats?jid=15550009999@s.whatsapp.net")
	if resp.StatusCode != http.StatusOK || len(contactChats["chats"].([]interface{})) < 2 {
		t.Fatalf("expected 2 chats for contact (direct + group), got %#v", contactChats)
	}

	resp, msgs := doGet(tcpClient, baseTCP, "/api/reads/messages?chat_jid="+chatJID+"&query=invoice&include_context=true&context_before=1&context_after=1")
	if resp.StatusCode != http.StatusOK || len(msgs["messages"].([]interface{})) != 3 {
		t.Fatalf("expected 3 messages with context window around msg-2, got %#v", msgs)
	}

	resp, msgCtx := doGet(tcpClient, baseTCP, "/api/reads/message-context?message_id=msg-2&chat_jid="+chatJID+"&before=1&after=1")
	if resp.StatusCode != http.StatusOK || len(msgCtx["before"].([]interface{})) != 1 || len(msgCtx["after"].([]interface{})) != 1 {
		t.Fatalf("unexpected message-context: %#v", msgCtx)
	}

	resp, state := doGet(tcpClient, baseTCP, "/api/reads/message-state?message_id=msg-2&chat_jid="+chatJID)
	if resp.StatusCode != http.StatusOK || len(state["states"].([]interface{})) != 1 {
		t.Fatalf("unexpected message-state: %#v", state)
	}

	resp, eventsResp := doGet(tcpClient, baseTCP, "/api/reads/events?limit=10")
	if resp.StatusCode != http.StatusOK || len(eventsResp["events"].([]interface{})) == 0 {
		t.Fatalf("unexpected events response: %#v", eventsResp)
	}

	resp, poll := doGet(tcpClient, baseTCP, "/api/reads/poll-results?poll_message_id=poll-1&chat_jid="+groupJID)
	if resp.StatusCode != http.StatusOK || poll["total_voters"].(float64) != 1 {
		t.Fatalf("unexpected poll-results response: %#v", poll)
	}

	resp, ids := doGet(tcpClient, baseTCP, "/api/reads/identities?identifier="+lidAlias)
	if resp.StatusCode != http.StatusOK || ids["canonical_jid"] != chatJID {
		t.Fatalf("unexpected identities response: %#v", ids)
	}

	resp, fts := doGet(tcpClient, baseTCP, "/api/reads/fts?query=invoice")
	if resp.StatusCode != http.StatusOK || len(fts["results"].([]interface{})) == 0 {
		t.Fatalf("unexpected fts response: %#v", fts)
	}
	resp, punctFTS := doGet(tcpClient, baseTCP, "/api/reads/fts?query=invoice%3Afollow-up%2B%22")
	if resp.StatusCode != http.StatusOK || len(punctFTS["results"].([]interface{})) == 0 {
		t.Fatalf("expected punctuation-heavy fts query to recover cleanly, got %d %#v", resp.StatusCode, punctFTS)
	}

	if udsPath != "" {
		udsClient := &http.Client{
			Timeout: 5 * time.Second,
			Transport: &http.Transport{
				DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
					return (&net.Dialer{}).DialContext(ctx, "unix", udsPath)
				},
			},
		}
		resp, udsHealth := doGet(udsClient, "http://bob-bridge.local", "/api/reads/health")
		if resp.StatusCode != http.StatusOK || udsHealth["success"] != true {
			t.Fatalf("UDS /api/reads/health failed (%d): %#v", resp.StatusCode, udsHealth)
		}
	}

	// Phonebook contact without an active chat row must still be searchable via contact_identities.
	if err := ms.upsertContactIdentity("15557778888@s.whatsapp.net", "15557778888@s.whatsapp.net", "pn", "Dr. Kavita Rao"); err != nil {
		t.Fatalf("upsertContactIdentity phonebook failed: %v", err)
	}
	resp, phonebookHits := doGet(tcpClient, baseTCP, "/api/reads/contacts/search?query=Kavita")
	if resp.StatusCode != http.StatusOK || len(phonebookHits["contacts"].([]interface{})) == 0 {
		t.Fatalf("expected phonebook-only contact search hit for Kavita, got %#v", phonebookHits)
	}

	// Messages should carry resolved sender_name alongside raw sender digits.
	firstMsg := msgs["messages"].([]interface{})[0].(map[string]interface{})
	if firstMsg["sender_name"] != "Aarav Patel" {
		t.Fatalf("expected resolved sender_name='Aarav Patel', got %#v", firstMsg["sender_name"])
	}

	// Pending replies should return recent inbound DMs while ignoring status@broadcast.
	recentInbound := time.Now().UTC().Add(-30 * time.Minute)
	if err := ms.StoreChat("status@broadcast", "Status Broadcast", recentInbound); err != nil {
		t.Fatalf("StoreChat status broadcast failed: %v", err)
	}
	if err := ms.StoreMessage("status-1", "status@broadcast", "15550009999", "Status post", recentInbound, false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text"}, false); err != nil {
		t.Fatalf("StoreMessage status failed: %v", err)
	}
	if err := ms.StoreMessage("recent-in-1", chatJID, "15550009999", "Can we call now?", recentInbound, false, "", "", "", nil, nil, nil, 0, MessageSemantics{Kind: "text"}, false); err != nil {
		t.Fatalf("StoreMessage recent inbound failed: %v", err)
	}
	resp, pendingResp := doGet(tcpClient, baseTCP, "/api/reads/pending-replies?since_hours=24")
	if resp.StatusCode != http.StatusOK || int(pendingResp["count"].(float64)) != 1 {
		t.Fatalf("expected 1 pending reply excluding status@broadcast, got %#v", pendingResp)
	}
	pendingItem := pendingResp["pending"].([]interface{})[0].(map[string]interface{})
	if pendingItem["chat_jid"] != chatJID || pendingItem["sender_name"] != "Aarav Patel" {
		t.Fatalf("unexpected pending-replies item: %#v", pendingItem)
	}
}

func TestEphemeralViewOnceAndMediaHelpers(t *testing.T) {
	ephemeralReply := &waProto.Message{
		EphemeralMessage: &waProto.FutureProofMessage{
			Message: &waProto.Message{
				ExtendedTextMessage: &waProto.ExtendedTextMessage{
					Text: proto.String("Disappearing hello"),
					ContextInfo: &waProto.ContextInfo{
						StanzaID: proto.String("orig-1"),
					},
				},
			},
		},
	}
	if txt := extractTextContent(ephemeralReply); txt != "Disappearing hello" {
		t.Fatalf("expected unwrapped ephemeral text, got %q", txt)
	}
	sem := extractMessageSemantics(ephemeralReply)
	if sem.Kind != "reply" || sem.QuotedMessageID != "orig-1" || sem.PayloadJSON == "{}" {
		t.Fatalf("unexpected ephemeral reply semantics: %+v", sem)
	}

	viewOnceImg := &waProto.Message{
		ViewOnceMessageV2: &waProto.FutureProofMessage{
			Message: &waProto.Message{
				ImageMessage: &waProto.ImageMessage{
					Caption:    proto.String("One-time photo"),
					Mimetype:   proto.String("image/jpeg"),
					FileLength: proto.Uint64(1234),
				},
			},
		},
	}
	if mType, _, _, _, _, _, mLen := extractMediaInfo(viewOnceImg); mType != "image" || mLen != 1234 {
		t.Fatalf("expected view-once image extraction, got type=%q len=%d", mType, mLen)
	}
	if txt := extractTextContent(viewOnceImg); txt != "One-time photo" {
		t.Fatalf("expected view-once caption, got %q", txt)
	}

	docCaption := &waProto.Message{
		DocumentWithCaptionMessage: &waProto.FutureProofMessage{
			Message: &waProto.Message{
				DocumentMessage: &waProto.DocumentMessage{
					FileName:   proto.String("receipt.pdf"),
					Caption:    proto.String("March bill"),
					FileLength: proto.Uint64(420),
				},
			},
		},
	}
	if mType, fname, _, _, _, _, _ := extractMediaInfo(docCaption); mType != "document" || fname != "receipt.pdf" {
		t.Fatalf("expected documentWithCaption extraction, got type=%q fname=%q", mType, fname)
	}
	if txt := extractTextContent(docCaption); txt != "March bill" {
		t.Fatalf("expected documentWithCaption text, got %q", txt)
	}

	jid, err := parseOutboundRecipientJID("+91 98765-43210")
	if err != nil || jid.String() != "919876543210@s.whatsapp.net" {
		t.Fatalf("unexpected formatted recipient JID: %v err=%v", jid, err)
	}
	heicDesc, err := describeOutboundMedia("/tmp/photo.heic")
	if err != nil || heicDesc.MIMEType != "image/heic" {
		t.Fatalf("unexpected HEIC descriptor: %+v err=%v", heicDesc, err)
	}
	mkvDesc, err := describeOutboundMedia("/tmp/clip.mkv")
	if err != nil || mkvDesc.MIMEType != "video/x-matroska" {
		t.Fatalf("unexpected MKV descriptor: %+v err=%v", mkvDesc, err)
	}
}

func TestPostScanHistorySyncAndSafeFTS(t *testing.T) {
	storeDir := filepath.Join(t.TempDir(), "store")
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	// Verify initial operationalSummary reports syncing_history before initial sync lands.
	preOps := ms.operationalSummary()
	preSync := preOps["sync"].(map[string]interface{})
	if preSync["stage"] != "syncing_history" || preSync["offline_sync_completed"] != false {
		t.Fatalf("expected pre-sync stage syncing_history, got %#v", preSync)
	}

	groupJID := "120363000999888@g.us"
	oldTS := uint64(1730000000)
	newTS := uint64(1730005000)
	// Supply oldest-first messages to verify newest timestamp wins, and AD-suffixed group participant + PushName.
	historyEvt := &events.HistorySync{
		Data: &waHistorySync.HistorySync{
			Conversations: []*waHistorySync.Conversation{
				{
					ID:   proto.String(groupJID),
					Name: proto.String("Founders Thread"),
					Messages: []*waHistorySync.HistorySyncMsg{
						{
							Message: &waWeb.WebMessageInfo{
								Key: &waCommon.MessageKey{
									RemoteJID:   proto.String(groupJID),
									FromMe:      proto.Bool(false),
									ID:          proto.String("H1"),
									Participant: proto.String("15558881111:12@s.whatsapp.net"),
								},
								PushName:         proto.String("Rohan Mehta"),
								MessageTimestamp: proto.Uint64(oldTS),
								Message:          &waProto.Message{Conversation: proto.String("Email alice@example.com for follow-up")},
							},
						},
						{
							Message: &waWeb.WebMessageInfo{
								Key: &waCommon.MessageKey{
									RemoteJID:   proto.String(groupJID),
									FromMe:      proto.Bool(false),
									ID:          proto.String("H2"),
									Participant: proto.String("15558881111:12@s.whatsapp.net"),
								},
								PushName:         proto.String("Rohan Mehta"),
								MessageTimestamp: proto.Uint64(newTS),
								Message:          &waProto.Message{Conversation: proto.String("C++ & follow-up status confirmed")},
							},
						},
					},
				},
			},
		},
	}

	logger := waLog.Noop
	handleHistorySync(nil, ms, historyEvt, logger)

	var storedChatTimeRaw interface{}
	if err := ms.db.QueryRow(`SELECT last_message_time FROM chats WHERE jid = ?`, groupJID).Scan(&storedChatTimeRaw); err != nil {
		t.Fatalf("failed to query imported group chat: %v", err)
	}
	wantISO := time.Unix(int64(newTS), 0).UTC().Format(time.RFC3339Nano)
	if got := formatDBTimestamp(storedChatTimeRaw); got != wantISO {
		t.Fatalf("expected newest timestamp %s from history sync, got %s", wantISO, got)
	}

	var storedSender string
	if err := ms.db.QueryRow(`SELECT sender FROM messages WHERE id = 'H1' AND chat_jid = ?`, groupJID).Scan(&storedSender); err != nil {
		t.Fatalf("failed to query H1 sender: %v", err)
	}
	if storedSender != "15558881111" {
		t.Fatalf("expected stripped participant sender 15558881111, got %q", storedSender)
	}

	// Verify AD-suffixed sender resolves display name cleanly via resolveSenderDisplayNames.
	records := []map[string]interface{}{{"sender": "15558881111:12@s.whatsapp.net"}}
	resolveSenderDisplayNames(ms.db, records)
	if records[0]["sender_name"] != "Rohan Mehta" {
		t.Fatalf("expected resolved sender_name Rohan Mehta for AD-suffixed sender, got %#v", records[0])
	}

	// Verify FTS special characters (@, -, ++) do not fail on /api/reads/fts and include sender_name.
	token := "post-scan-fts-secret"
	server, _, err := startRESTServerWithToken(nil, ms, 0, token)
	if err != nil {
		t.Fatalf("startRESTServerWithToken failed: %v", err)
	}
	t.Cleanup(func() { server.Close() })
	client := &http.Client{Timeout: 5 * time.Second}
	doAuthGet := func(rawQuery string) (int, map[string]interface{}) {
		req, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/reads/fts?query="+url.QueryEscape(rawQuery), nil)
		req.Header.Set("X-BOB-Bridge-Token", token)
		resp, err := client.Do(req)
		if err != nil {
			t.Fatalf("request failed: %v", err)
		}
		defer resp.Body.Close()
		var out map[string]interface{}
		_ = json.NewDecoder(resp.Body).Decode(&out)
		return resp.StatusCode, out
	}

	for _, special := range []string{"follow-up", "alice@example.com", "C++"} {
		code, payload := doAuthGet(special)
		if code != http.StatusOK || payload["success"] != true {
			t.Fatalf("expected safe FTS fallback HTTP 200 for %q, got %d %#v", special, code, payload)
		}
		hits := payload["results"].([]interface{})
		if len(hits) == 0 {
			t.Fatalf("expected at least 1 hit for %q, got %#v", special, payload)
		}
		first := hits[0].(map[string]interface{})
		if first["sender_name"] != "Rohan Mehta" {
			t.Fatalf("expected sender_name on FTS result for %q, got %#v", special, first)
		}
	}
}

func TestCanonicalTimestampStorageAndChronologicalChatOrder(t *testing.T) {
	storeDir := filepath.Join(t.TempDir(), "store")
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	// Seed an imported ISO-'T' timestamp at 08:00Z, then overwrite via StoreChat with a newer
	// UTC time converted from a non-UTC zone (15:30+05:30 == 10:00Z). Even though 'T' > ' '
	// lexically, julianday ordering must pick 10:00Z and keep it when an older 07:00Z arrives.
	chatMixed := "15550001001@s.whatsapp.net"
	if _, err := ms.db.Exec(
		`INSERT INTO chats (jid, name, last_message_time) VALUES (?, ?, ?)`,
		chatMixed, "Mixed Format Chat", "2026-05-01T08:00:00Z",
	); err != nil {
		t.Fatalf("failed to seed ISO chat: %v", err)
	}
	istLoc := time.FixedZone("IST", 5*3600+30*60)
	newerLocal := time.Date(2026, 5, 1, 15, 30, 0, 0, istLoc) // 2026-05-01 10:00:00+00:00
	if err := ms.StoreChat(chatMixed, "Mixed Format Chat", newerLocal); err != nil {
		t.Fatalf("StoreChat newer failed: %v", err)
	}
	olderUTC := time.Date(2026, 5, 1, 7, 0, 0, 0, time.UTC)
	if err := ms.StoreChat(chatMixed, "Mixed Format Chat", olderUTC); err != nil {
		t.Fatalf("StoreChat older failed: %v", err)
	}

	var rawStored string
	if err := ms.db.QueryRow(`SELECT CAST(last_message_time AS TEXT) FROM chats WHERE jid = ?`, chatMixed).Scan(&rawStored); err != nil {
		t.Fatalf("query stored timestamp failed: %v", err)
	}
	if rawStored != "2026-05-01 10:00:00+00:00" {
		t.Fatalf("expected canonical UTC sqlite format 2026-05-01 10:00:00+00:00, got %q", rawStored)
	}

	// Seed two additional chats at 09:00Z ('T' ISO) and 07:00Z (' ' sqlite) and verify
	// /api/reads/chats?sort_by=last_active orders true UTC descending: 10:00 > 09:00 > 07:00.
	chatISO := "15550001002@s.whatsapp.net"
	if _, err := ms.db.Exec(
		`INSERT INTO chats (jid, name, last_message_time) VALUES (?, ?, ?)`,
		chatISO, "ISO Nine AM", "2026-05-01T09:00:00Z",
	); err != nil {
		t.Fatalf("failed to seed ISO nine AM chat: %v", err)
	}
	chatOlder := "15550001003@s.whatsapp.net"
	if err := ms.StoreChat(chatOlder, "SQLite Seven AM", olderUTC); err != nil {
		t.Fatalf("StoreChat seven AM failed: %v", err)
	}

	token := "canonical-time-token"
	server, _, err := startRESTServerWithToken(nil, ms, 0, token)
	if err != nil {
		t.Fatalf("startRESTServerWithToken failed: %v", err)
	}
	t.Cleanup(func() { server.Close() })

	req, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/reads/chats?sort_by=last_active&limit=10", nil)
	req.Header.Set("X-BOB-Bridge-Token", token)
	resp, err := (&http.Client{Timeout: 5 * time.Second}).Do(req)
	if err != nil {
		t.Fatalf("GET /api/reads/chats failed: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected HTTP 200 for /api/reads/chats, got %d", resp.StatusCode)
	}
	var chatsPayload map[string]interface{}
	if err := json.NewDecoder(resp.Body).Decode(&chatsPayload); err != nil {
		t.Fatalf("decode chats response failed: %v", err)
	}
	rows := chatsPayload["chats"].([]interface{})
	if len(rows) < 3 {
		t.Fatalf("expected 3 chats, got %d", len(rows))
	}
	gotOrder := []string{
		rows[0].(map[string]interface{})["jid"].(string),
		rows[1].(map[string]interface{})["jid"].(string),
		rows[2].(map[string]interface{})["jid"].(string),
	}
	if gotOrder[0] != chatMixed || gotOrder[1] != chatISO || gotOrder[2] != chatOlder {
		t.Fatalf("expected chronological order [%s, %s, %s], got %v", chatMixed, chatISO, chatOlder, gotOrder)
	}

	// Verify batch per-conversation HistorySync transactions commit multiple chats/messages without deadlocking MaxOpenConns(1).
	convA := "15550002001@s.whatsapp.net"
	convB := "15550002002@s.whatsapp.net"
	batchEvt := &events.HistorySync{
		Data: &waHistorySync.HistorySync{
			Conversations: []*waHistorySync.Conversation{
				{
					ID:   proto.String(convA),
					Name: proto.String("Batch Alpha"),
					Messages: []*waHistorySync.HistorySyncMsg{
						{
							Message: &waWeb.WebMessageInfo{
								Key: &waCommon.MessageKey{
									RemoteJID: proto.String(convA),
									FromMe:    proto.Bool(false),
									ID:        proto.String("BA-1"),
								},
								PushName:         proto.String("Alpha Sender"),
								MessageTimestamp: proto.Uint64(1777630000),
								Message:          &waProto.Message{Conversation: proto.String("Batch alpha message one")},
							},
						},
						{
							Message: &waWeb.WebMessageInfo{
								Key: &waCommon.MessageKey{
									RemoteJID: proto.String(convA),
									FromMe:    proto.Bool(false),
									ID:        proto.String("BA-2"),
								},
								PushName:         proto.String("Alpha Sender"),
								MessageTimestamp: proto.Uint64(1777630100),
								Message:          &waProto.Message{Conversation: proto.String("Batch alpha message two")},
							},
						},
					},
				},
				{
					ID:   proto.String(convB),
					Name: proto.String("Batch Beta"),
					Messages: []*waHistorySync.HistorySyncMsg{
						{
							Message: &waWeb.WebMessageInfo{
								Key: &waCommon.MessageKey{
									RemoteJID:   proto.String(convB),
									FromMe:      proto.Bool(false),
									ID:          proto.String("BB-1"),
									Participant: proto.String("15550002002:4@s.whatsapp.net"),
								},
								PushName:         proto.String("Beta Sender"),
								MessageTimestamp: proto.Uint64(1777630200),
								Message:          &waProto.Message{Conversation: proto.String("Batch beta message one")},
							},
						},
					},
				},
			},
		},
	}
	handleHistorySync(nil, ms, batchEvt, waLog.Noop)

	var msgCount int
	if err := ms.db.QueryRow(`SELECT COUNT(*) FROM messages WHERE id IN ('BA-1', 'BA-2', 'BB-1')`).Scan(&msgCount); err != nil {
		t.Fatalf("query batch synced messages failed: %v", err)
	}
	if msgCount != 3 {
		t.Fatalf("expected 3 batch-synced messages committed, got %d", msgCount)
	}
	var convBTimeRaw interface{}
	if err := ms.db.QueryRow(`SELECT last_message_time FROM chats WHERE jid = ?`, convB).Scan(&convBTimeRaw); err != nil {
		t.Fatalf("query Batch Beta chat failed: %v", err)
	}
	if got := formatDBTimestamp(convBTimeRaw); got != time.Unix(1777630200, 0).UTC().Format(time.RFC3339Nano) {
		t.Fatalf("unexpected Batch Beta timestamp %q", got)
	}

	// Verify /api/reads/messages and /api/reads/contact-chats match AD-suffixed (:device) senders.
	if _, err := ms.db.Exec(
		`INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me) VALUES (?, ?, ?, ?, ?, ?)`,
		"BA-AD", convA, "15550009999:7@s.whatsapp.net", "Device-suffixed sender ping", "2026-05-01 11:00:00+00:00", 0,
	); err != nil {
		t.Fatalf("failed to seed AD-suffixed sender message: %v", err)
	}
	httpClient := &http.Client{Timeout: 5 * time.Second}
	msgReq, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/reads/messages?sender_phone_number=15550009999@s.whatsapp.net&include_context=false", nil)
	msgReq.Header.Set("X-BOB-Bridge-Token", token)
	msgResp, err := httpClient.Do(msgReq)
	if err != nil {
		t.Fatalf("GET /api/reads/messages failed: %v", err)
	}
	defer msgResp.Body.Close()
	var msgPayload map[string]interface{}
	if err := json.NewDecoder(msgResp.Body).Decode(&msgPayload); err != nil {
		t.Fatalf("decode messages payload failed: %v", err)
	}
	matchedMsgs := msgPayload["messages"].([]interface{})
	if len(matchedMsgs) != 1 || matchedMsgs[0].(map[string]interface{})["id"] != "BA-AD" {
		t.Fatalf("expected AD-suffixed sender message BA-AD, got %#v", msgPayload)
	}

	ccReq, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/reads/contact-chats?jid=15550009999:3@s.whatsapp.net", nil)
	ccReq.Header.Set("X-BOB-Bridge-Token", token)
	ccResp, err := httpClient.Do(ccReq)
	if err != nil {
		t.Fatalf("GET /api/reads/contact-chats failed: %v", err)
	}
	defer ccResp.Body.Close()
	var ccPayload map[string]interface{}
	if err := json.NewDecoder(ccResp.Body).Decode(&ccPayload); err != nil {
		t.Fatalf("decode contact-chats payload failed: %v", err)
	}
	ccChats := ccPayload["chats"].([]interface{})
	if len(ccChats) != 1 || ccChats[0].(map[string]interface{})["jid"] != convA {
		t.Fatalf("expected contact-chats to find %s via AD-suffixed sender, got %#v", convA, ccPayload)
	}

	adPN, err := parseOutboundRecipientJID("15550001111:14@s.whatsapp.net")
	if err != nil || adPN.String() != "15550001111@s.whatsapp.net" {
		t.Fatalf("expected AD-stripped PN JID, got %q (err=%v)", adPN.String(), err)
	}
	adLID, err := parseOutboundRecipientJID("987654321:2@lid")
	if err != nil || adLID.String() != "987654321@lid" {
		t.Fatalf("expected AD-stripped LID JID, got %q (err=%v)", adLID.String(), err)
	}

	// Verify Windows/POSIX forbidden filename characters & separators are sanitized cleanly.
	sanitizedName := safeMediaFilename(`sub\dir/report:2026?v=1*.pdf`, "M-FN", "document")
	if sanitizedName != "report_2026_v=1_.pdf" {
		t.Fatalf("unexpected sanitized media filename: %q", sanitizedName)
	}
	fallbackName := safeMediaFilename("...", "M-DOTS", "image")
	if len(fallbackName) == 0 || fallbackName == "." || fallbackName == ".." {
		t.Fatalf("expected hash fallback for dot-only filename, got %q", fallbackName)
	}

	// Verify /api/reads/direct-chat matches formatted international phone strings cleanly.
	dcReq, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/reads/direct-chat?sender_phone_number=%2B1%20(555)%20000-1001", nil)
	dcReq.Header.Set("X-BOB-Bridge-Token", token)
	dcResp, err := httpClient.Do(dcReq)
	if err != nil {
		t.Fatalf("GET /api/reads/direct-chat failed: %v", err)
	}
	defer dcResp.Body.Close()
	var dcPayload map[string]interface{}
	if err := json.NewDecoder(dcResp.Body).Decode(&dcPayload); err != nil {
		t.Fatalf("decode direct-chat payload failed: %v", err)
	}
	if dcResp.StatusCode != http.StatusOK || dcPayload["chat"].(map[string]interface{})["jid"] != chatMixed {
		t.Fatalf("expected formatted phone lookup to find %s, got (%d) %#v", chatMixed, dcResp.StatusCode, dcPayload)
	}
}

func TestMurphyFTSPunctuationWildcardsAndChronology(t *testing.T) {
	storeDir := filepath.Join(t.TempDir(), "store")
	ms, err := NewMessageStoreAt(storeDir)
	if err != nil {
		t.Fatalf("NewMessageStoreAt failed: %v", err)
	}
	defer ms.Close()

	chatJID := "15557770000@s.whatsapp.net"
	if err := ms.StoreChat(chatJID, "Murphy Chaos", time.Date(2026, 12, 3, 8, 30, 0, 0, time.UTC)); err != nil {
		t.Fatalf("StoreChat failed: %v", err)
	}

	// Mix legacy Go .String(), ISO-'T', and SQLite space timestamps in out-of-lexical order.
	rowsToSeed := []struct {
		id      string
		content string
		ts      string
	}{
		{"M-OLD-ISO", "murphy earliest ISO message", "2026-12-01T12:00:00Z"},
		{"M-MID-SQL", "murphy middle SQLite message", "2026-12-02 09:00:00+00:00"},
		{"M-NEW-GO", "murphy newest legacy go string message", "2026-12-03 08:30:00 +0000 UTC"},
		{"M-DASHES", "Separator marker --- confirmed", "2026-12-03 09:00:00+00:00"},
		{"M-PLUSES", "Boost signal +++ acknowledged", "2026-12-03 09:05:00+00:00"},
		{"M-PERCENT", "Discount 100% applied cleanly", "2026-12-03 09:10:00+00:00"},
		{"M-OTHER-NUM", "Count 1000 applied cleanly", "2026-12-03 09:11:00+00:00"},
	}
	for _, row := range rowsToSeed {
		if _, err := ms.db.Exec(
			`INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me) VALUES (?, ?, ?, ?, ?, ?)`,
			row.id, chatJID, chatJID, row.content, row.ts, 0,
		); err != nil {
			t.Fatalf("insert message %s failed: %v", row.id, err)
		}
	}

	token := "murphy-fts-secret"
	server, _, err := startRESTServerWithToken(nil, ms, 0, token)
	if err != nil {
		t.Fatalf("startRESTServerWithToken failed: %v", err)
	}
	t.Cleanup(func() { server.Close() })
	client := &http.Client{Timeout: 5 * time.Second}

	doFTS := func(rawQuery string) (int, map[string]interface{}) {
		req, _ := http.NewRequest(http.MethodGet, "http://"+server.Addr+"/api/reads/fts?query="+url.QueryEscape(rawQuery), nil)
		req.Header.Set("X-BOB-Bridge-Token", token)
		resp, err := client.Do(req)
		if err != nil {
			t.Fatalf("FTS GET %q failed: %v", rawQuery, err)
		}
		defer resp.Body.Close()
		var out map[string]interface{}
		_ = json.NewDecoder(resp.Body).Decode(&out)
		return resp.StatusCode, out
	}

	// 1) Chronological descending order across mixed timestamp formats: NEW > MID > OLD.
	code, murphyRes := doFTS("murphy")
	if code != http.StatusOK || murphyRes["success"] != true {
		t.Fatalf("expected 200 on murphy FTS query, got %d %#v", code, murphyRes)
	}
	hits := murphyRes["results"].([]interface{})
	if len(hits) != 3 {
		t.Fatalf("expected 3 hits for murphy, got %d (%#v)", len(hits), hits)
	}
	gotOrder := []string{
		hits[0].(map[string]interface{})["id"].(string),
		hits[1].(map[string]interface{})["id"].(string),
		hits[2].(map[string]interface{})["id"].(string),
	}
	wantOrder := []string{"M-NEW-GO", "M-MID-SQL", "M-OLD-ISO"}
	for idx := range wantOrder {
		if gotOrder[idx] != wantOrder[idx] {
			t.Fatalf("unexpected chronological FTS order %v, want %v", gotOrder, wantOrder)
		}
	}

	// 2) Pure punctuation must route safely to escaped LIKE and return real hits.
	for _, tc := range []struct {
		query  string
		wantID string
	}{
		{"---", "M-DASHES"},
		{"+++", "M-PLUSES"},
	} {
		code, res := doFTS(tc.query)
		if code != http.StatusOK || res["success"] != true {
			t.Fatalf("expected HTTP 200 for punctuation query %q, got %d %#v", tc.query, code, res)
		}
		items := res["results"].([]interface{})
		if len(items) != 1 || items[0].(map[string]interface{})["id"] != tc.wantID {
			t.Fatalf("expected %s for punctuation query %q, got %#v", tc.wantID, tc.query, items)
		}
	}

	// 3) Adversarial / broken FTS5 operator expressions must never return HTTP 500.
	for _, adversarial := range []string{`"""`, `OR`, `AND (()`, `NOT *`, `"'--`, `%_%`} {
		code, res := doFTS(adversarial)
		if code != http.StatusOK || res["success"] != true {
			t.Fatalf("adversarial FTS input %q crashed with %d: %#v", adversarial, code, res)
		}
		if adversarial == `%_%` && len(res["results"].([]interface{})) != 0 {
			t.Fatalf("expected escaped wildcard %%_%% not to match ordinary rows, got %#v", res["results"])
		}
	}
}

func TestMurphySafeMediaFilenameAndNilProto(t *testing.T) {
	// Windows DOS reserved names (with or without extensions/trailing space) must be neutralized.
	reservedInputs := []string{
		"CON", "prn", "Aux.txt", "nul.pdf", "COM1.log", "com9.tar.gz", "LPT1", "lpt9.bin", "con .pdf", `..\..\dir\NUL.pdf`,
	}
	for _, input := range reservedInputs {
		got := safeMediaFilename(input, "M-RESERVED", "document")
		stem := got
		if dot := strings.IndexByte(stem, '.'); dot >= 0 {
			stem = stem[:dot]
		}
		if isWindowsReservedDeviceName(stem) || got == "" || !strings.HasPrefix(got, "_") {
			t.Fatalf("safeMediaFilename(%q) left unsafe DOS stem: %q", input, got)
		}
	}

	// Overlong UTF-8 filename + huge extension must stay strictly bounded & valid UTF-8.
	hugeName := strings.Repeat("अ", 140) + "." + strings.Repeat("x", 90)
	bounded := safeMediaFilename(hugeName, "M-LONG", "document")
	if len(bounded) > 205 || !utf8.ValidString(bounded) {
		t.Fatalf("expected bounded valid UTF-8 filename <= 205 bytes, got len=%d valid=%v (%q)", len(bounded), utf8.ValidString(bounded), bounded)
	}
	scoped := messageScopedMediaFilename(hugeName, "M-LONG", "document")
	if len(scoped) > 64 {
		t.Fatalf("expected bounded message-scoped filename <= 64 bytes, got len=%d (%q)", len(scoped), scoped)
	}

	// Nil / empty wrapped WhatsApp protobuf containers must never panic.
	if inner, eph, vo := unwrapWhatsAppMessage(nil); inner != nil || eph || vo {
		t.Fatalf("expected nil unwrap result, got %v %v %v", inner, eph, vo)
	}
	deepNil := &waProto.Message{
		EphemeralMessage: &waProto.FutureProofMessage{
			Message: &waProto.Message{
				ViewOnceMessageV2: &waProto.FutureProofMessage{},
			},
		},
	}
	if text := extractTextContent(deepNil); text != "" {
		t.Fatalf("expected empty text for partially nil nested wrapper, got %q", text)
	}
	if ctx := messageContextInfo(nil); ctx != nil {
		t.Fatalf("expected nil context info for nil proto, got %#v", ctx)
	}
}

func TestReadMessageStateHandlesSQLNullFields(t *testing.T) {
	store, err := NewMessageStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewMessageStoreAt: %v", err)
	}
	defer store.Close()

	mux := http.NewServeMux()
	registerReadRoutes(mux, nil, store)

	if _, err := store.db.Exec(
		`INSERT INTO chats (jid, name, last_message_time) VALUES ('15550001111@s.whatsapp.net', 'Null Fields Chat', '2026-12-15 10:00:00')`,
	); err != nil {
		t.Fatalf("insert chat: %v", err)
	}
	if _, err := store.db.Exec(
		`INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename)
		 VALUES ('MSG-NULL-1', '15550001111@s.whatsapp.net', NULL, NULL, '2026-12-15 10:00:00', 0, NULL, NULL)`,
	); err != nil {
		t.Fatalf("insert nullable message: %v", err)
	}
	if _, err := store.db.Exec(
		`INSERT INTO message_events (target_message_id, chat_jid, event_kind, actor_jid, value, source_message_id, occurred_at)
		 VALUES ('MSG-NULL-1', '15550001111@s.whatsapp.net', 'edit', '15550001111@s.whatsapp.net', '', 'SRC-1', '2026-12-15 10:01:00')`,
	); err != nil {
		t.Fatalf("insert nullable event: %v", err)
	}
	if _, err := store.db.Exec(
		`INSERT INTO message_receipts (message_id, chat_jid, receipt_type, receipt_timestamp, message_sender)
		 VALUES ('MSG-NULL-1', '15550001111@s.whatsapp.net', 'read', '2026-12-15 10:02:00', '')`,
	); err != nil {
		t.Fatalf("insert nullable receipt: %v", err)
	}

	req := httptest.NewRequest(http.MethodGet, "/api/reads/message-state?message_id=MSG-NULL-1&chat_jid=15550001111@s.whatsapp.net", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected HTTP 200 for /api/reads/message-state with SQL NULL columns, got %d: %s", rec.Code, rec.Body.String())
	}
	var payload struct {
		Success bool                     `json:"success"`
		States  []map[string]interface{} `json:"states"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if !payload.Success || len(payload.States) != 1 || payload.States[0]["message"] == nil {
		t.Fatalf("expected valid populated message state despite NULL columns, got %+v", payload)
	}
}
