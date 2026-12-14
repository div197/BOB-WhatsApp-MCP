package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestParseBridgeConfigFlagsAndEnv(t *testing.T) {
	env := map[string]string{
		"BOB_WHATSAPP_HOME": "/tmp/bob-home",
		"BOB_WHATSAPP_PORT": "9091",
		"PHONE_NUMBER":      "15550001111",
	}
	getenv := func(key string) string { return env[key] }

	cfg, err := parseBridgeConfig([]string{"--pair-only", "--qr-web", "--proxy", "socks5://127.0.0.1:9050"}, getenv)
	if err != nil {
		t.Fatalf("parseBridgeConfig failed: %v", err)
	}
	wantStore := filepath.Join("/tmp/bob-home", "bridge", "store")
	if cfg.storeDir != wantStore || cfg.port != 9091 || !cfg.pairOnly || !cfg.qrWeb || cfg.phone != "15550001111" || cfg.proxyURL != "socks5://127.0.0.1:9050" {
		t.Fatalf("unexpected bridge config: %+v", cfg)
	}

	overrideCfg, err := parseBridgeConfig([]string{"--data-dir=/custom/data", "--port=0", "--phone=15559998888", "--pair-sync-wait=8s"}, getenv)
	if err != nil {
		t.Fatalf("override parse failed: %v", err)
	}
	if overrideCfg.storeDir != filepath.Join("/custom/data", "store") || overrideCfg.port != 0 || overrideCfg.phone != "15559998888" || overrideCfg.pairSyncWait.Seconds() != 8 {
		t.Fatalf("unexpected override config: %+v", overrideCfg)
	}

	envWaitCfg, err := parseBridgeConfig(nil, func(key string) string {
		if key == "BOB_WHATSAPP_PAIR_SYNC_WAIT" {
			return "120" // must clamp to 60s
		}
		return ""
	})
	if err != nil || envWaitCfg.pairSyncWait.Seconds() != 60 {
		t.Fatalf("expected clamped 60s pairSyncWait from env, got %+v err=%v", envWaitCfg, err)
	}

	conv := struct {
		DisplayName *string
		Name        *string
	}{Name: protoStrPtr("Direct Friend")}
	if got := extractConversationDisplayName(&conv); got != "Direct Friend" {
		t.Fatalf("unexpected extracted conversation name: %q", got)
	}
}

func protoStrPtr(s string) *string { return &s }

func TestSQLiteFileDSNHandlesPathsAndPragmas(t *testing.T) {
	tempFile := filepath.Join(t.TempDir(), "messages.db")
	dsn, err := sqliteFileDSN(tempFile, true, 5000)
	if err != nil {
		t.Fatalf("sqliteFileDSN failed: %v", err)
	}
	if !strings.HasPrefix(dsn, "file:///") {
		t.Fatalf("expected RFC 8089 file:/// URI, got %q", dsn)
	}
	if !strings.Contains(dsn, "foreign_keys") || !strings.Contains(dsn, "busy_timeout") || !strings.Contains(dsn, "WAL") {
		t.Fatalf("missing required sqlite pragmas in DSN: %q", dsn)
	}
}

func TestWriteRuntimeFileAndRemove(t *testing.T) {
	dir := t.TempDir()
	runtimePath := filepath.Join(dir, "bridge.runtime.json")
	if err := writeRuntimeFile(runtimePath, "127.0.0.1:43210", filepath.Join(dir, "store")); err != nil {
		t.Fatalf("writeRuntimeFile failed: %v", err)
	}
	raw, err := os.ReadFile(runtimePath)
	if err != nil {
		t.Fatal(err)
	}
	var payload map[string]interface{}
	if err := json.Unmarshal(raw, &payload); err != nil {
		t.Fatal(err)
	}
	if payload["api_base_url"] != "http://127.0.0.1:43210/api" || int(payload["port"].(float64)) != 43210 {
		t.Fatalf("unexpected runtime payload: %+v", payload)
	}
	wantStoreID := bridgeStoreFingerprint(filepath.Join(dir, "store"))
	if payload["bridge"] != "bob-whatsapp-mcp" || payload["store_id"] != wantStoreID || len(wantStoreID) != 16 {
		t.Fatalf("unexpected runtime bridge identity: got=(%v, %v) want=%q", payload["bridge"], payload["store_id"], wantStoreID)
	}
	removeRuntimeFile(runtimePath)
	if _, err := os.Stat(runtimePath); !os.IsNotExist(err) {
		t.Fatalf("expected runtime file to be removed")
	}
}

func TestQRWebServerLifecycle(t *testing.T) {
	srv, err := startQRWebServer()
	if err != nil {
		t.Fatalf("startQRWebServer failed: %v", err)
	}
	defer srv.Close()

	if err := srv.UpdateCode("synthetic-qr-payload"); err != nil {
		t.Fatalf("UpdateCode failed: %v", err)
	}
	statusResp, err := http.Get(srv.url + "qr/status")
	if err != nil {
		t.Fatal(err)
	}
	var st map[string]interface{}
	_ = json.NewDecoder(statusResp.Body).Decode(&st)
	statusResp.Body.Close()
	if statusResp.StatusCode != http.StatusOK || st["has_qr"] != true || int(st["seq"].(float64)) != 1 {
		t.Fatalf("unexpected /qr/status before pair: %#v", st)
	}

	resp, err := http.Get(srv.url + "qr.png")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var buf bytes.Buffer
	_, _ = buf.ReadFrom(resp.Body)
	if resp.StatusCode != http.StatusOK || !bytes.HasPrefix(buf.Bytes(), []byte("\x89PNG\r\n\x1a\n")) {
		t.Fatalf("expected valid PNG response, got status=%d bytes=%d", resp.StatusCode, buf.Len())
	}
	srv.MarkPaired()
	pageResp, err := http.Get(srv.url)
	if err != nil {
		t.Fatal(err)
	}
	pageResp.Body.Close()
	if pageResp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 OK after pairing, got %d", pageResp.StatusCode)
	}
	srv.WaitPairedScreenServed(500_000_000)

	// Separate instance cleanly reports failure/expiry state via JSON and HTML.
	failedSrv, err := startQRWebServer()
	if err != nil {
		t.Fatalf("startQRWebServer (failed branch) failed: %v", err)
	}
	defer failedSrv.Close()
	failedSrv.MarkFailed("pairing timed out")
	failStatusResp, err := http.Get(failedSrv.url + "qr/status")
	if err != nil {
		t.Fatal(err)
	}
	var failStatus map[string]interface{}
	_ = json.NewDecoder(failStatusResp.Body).Decode(&failStatus)
	failStatusResp.Body.Close()
	if failStatus["failed"] != true || failStatus["error"] != "pairing timed out" {
		t.Fatalf("unexpected failed /qr/status payload: %#v", failStatus)
	}
	failPageResp, err := http.Get(failedSrv.url)
	if err != nil {
		t.Fatal(err)
	}
	var failHTML bytes.Buffer
	_, _ = failHTML.ReadFrom(failPageResp.Body)
	failPageResp.Body.Close()
	if failPageResp.StatusCode != http.StatusOK || !bytes.Contains(failHTML.Bytes(), []byte("QR Pairing Session Ended")) {
		t.Fatalf("expected failure screen HTML, got status=%d", failPageResp.StatusCode)
	}
	failedSrv.WaitFailedScreenServed(500_000_000)
}

func TestNormalizePairingPhone(t *testing.T) {
	for input, want := range map[string]string{
		"":                "",
		"15551234567":     "15551234567",
		"+91 98765-43210": "919876543210",
		"+1 (555) 123-45": "155512345",
	} {
		got, err := normalizePairingPhone(input)
		if err != nil || got != want {
			t.Fatalf("normalizePairingPhone(%q) = (%q, %v), want %q", input, got, err, want)
		}
	}
	for _, bad := range []string{"123", "abc1234567", "+1234567890123456"} {
		if _, err := normalizePairingPhone(bad); err == nil {
			t.Fatalf("expected normalizePairingPhone(%q) to fail", bad)
		}
	}
}

func TestRotatingLogSinkAndConfigFlag(t *testing.T) {
	cfg, err := parseBridgeConfig([]string{"--log-file", "/tmp/bob-bridge.log"}, func(string) string { return "" })
	if err != nil || cfg.logFile != "/tmp/bob-bridge.log" {
		t.Fatalf("expected --log-file parsed, got cfg=%+v err=%v", cfg, err)
	}
	logPath := filepath.Join(t.TempDir(), "bridge.stdout.log")
	sink, err := openRotatingLogSink(logPath, 64)
	if err != nil {
		t.Fatalf("openRotatingLogSink failed: %v", err)
	}
	defer sink.Close()
	logger := newBridgeLogger(sink, "Client", "WARN")
	for i := 0; i < 6; i++ {
		logger.Warnf("long-horizon warning entry number %d", i)
	}
	if _, err := os.Stat(logPath + ".1"); err != nil {
		t.Fatalf("expected rotated backup log %s.1: %v", logPath, err)
	}
}
