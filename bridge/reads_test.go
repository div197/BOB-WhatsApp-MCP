package main

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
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
