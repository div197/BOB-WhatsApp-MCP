package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"net"
	"net/http"
	urlpkg "net/url"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	waLog "go.mau.fi/whatsmeow/util/log"
	_ "modernc.org/sqlite"
	"rsc.io/qr"
)

const sqliteDriverName = "sqlite"
const defaultMaxLogBytes int64 = 10 * 1024 * 1024

// bridgeVersion may be overridden at build time via -ldflags "-X main.bridgeVersion=...".
var bridgeVersion = "0.1.0"

func envBoundedDurationSeconds(envKey string, fallbackSec, minSec, maxSec int) time.Duration {
	raw := strings.TrimSpace(os.Getenv(envKey))
	if raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil {
			if parsed < minSec {
				parsed = minSec
			} else if parsed > maxSec {
				parsed = maxSec
			}
			return time.Duration(parsed) * time.Second
		}
	}
	return time.Duration(fallbackSec) * time.Second
}

type bridgeConfig struct {
	storeDir     string
	port         int
	udsPath      string
	runtimeFile  string
	tokenFile    string
	logFile      string
	proxyURL     string
	phone        string
	pairOnly     bool
	pairSyncWait time.Duration
	qrWeb        bool
	showVersion  bool
	showHelp     bool
	printConfig  bool
}

func bridgeUsageText() string {
	return `BOB WhatsApp Bridge (` + bridgeVersion + `) — Pure-Go WhatsApp Web multidevice daemon

Usage:
  bob-whatsapp-bridge [flags] [phone_number]

Flags:
  --store-dir <dir>       Session & messages SQLite store directory (env: BOB_WHATSAPP_STORE_DIR)
  --data-dir <dir>        Base data directory (uses <dir>/store; env: BOB_WHATSAPP_DATA_DIR)
  --port <port>           Loopback TCP port for HTTP API (default 8080; env: BOB_WHATSAPP_PORT)
  --uds <socket_path>     Optional Unix domain socket path for token-authenticated IPC (env: BOB_WHATSAPP_BRIDGE_UDS)
  --runtime-file <path>   Runtime metadata JSON file path (env: BOB_WHATSAPP_RUNTIME_FILE)
  --token-file <path>     Shared bearer token file path (env: BOB_WHATSAPP_BRIDGE_TOKEN_FILE)
  --log-file <path>       Self-rotating bridge log file path (env: BOB_WHATSAPP_BRIDGE_LOG_FILE)
  --proxy <url>           HTTP/SOCKS5 proxy URL (env: BOB_WHATSAPP_PROXY)
  --phone <number>        Pair via 8-digit phone link code instead of QR
  --qr-web                Serve local pairing QR web page on loopback
  --pair-only             Exit cleanly after pairing succeeds
  --pair-sync-wait <dur>  Optional post-pair initial sync wait window (e.g. 8s; env: BOB_WHATSAPP_PAIR_SYNC_WAIT)
  --print-config          Print resolved bridge configuration as JSON and exit
  --version, -v           Print bridge version and exit
  --help, -h              Show this help text and exit
`
}

func defaultStoreDir(getenv func(string) string) string {
	if storeDir := strings.TrimSpace(getenv("BOB_WHATSAPP_STORE_DIR")); storeDir != "" {
		return storeDir
	}
	if dataDir := strings.TrimSpace(getenv("BOB_WHATSAPP_DATA_DIR")); dataDir != "" {
		return filepath.Join(dataDir, "store")
	}
	if home := strings.TrimSpace(getenv("BOB_WHATSAPP_HOME")); home != "" {
		return filepath.Join(home, "bridge", "store")
	}
	return "store"
}

func parseBoundedDuration(raw string, maxDur time.Duration) (time.Duration, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return 0, nil
	}
	var parsed time.Duration
	var err error
	if secs, intErr := strconv.Atoi(trimmed); intErr == nil {
		parsed = time.Duration(secs) * time.Second
	} else {
		parsed, err = time.ParseDuration(trimmed)
		if err != nil {
			return 0, err
		}
	}
	if parsed < 0 {
		parsed = 0
	}
	if maxDur > 0 && parsed > maxDur {
		parsed = maxDur
	}
	return parsed, nil
}

func extractConversationDisplayName(conversation interface{}) string {
	if conversation == nil {
		return ""
	}
	v := reflect.ValueOf(conversation)
	if v.Kind() == reflect.Ptr {
		if v.IsNil() {
			return ""
		}
		v = v.Elem()
	}
	if v.Kind() != reflect.Struct {
		return ""
	}
	for _, fieldName := range []string{"DisplayName", "Name", "Username"} {
		field := v.FieldByName(fieldName)
		if !field.IsValid() {
			continue
		}
		var candidate string
		if field.Kind() == reflect.Ptr {
			if !field.IsNil() && field.Elem().Kind() == reflect.String {
				candidate = field.Elem().String()
			}
		} else if field.Kind() == reflect.String {
			candidate = field.String()
		}
		if cleaned := strings.TrimSpace(candidate); cleaned != "" {
			return cleaned
		}
	}
	return ""
}

func parseBridgeConfig(args []string, getenv func(string) string) (bridgeConfig, error) {
	cfg := bridgeConfig{
		storeDir:    defaultStoreDir(getenv),
		port:        8080,
		udsPath:     strings.TrimSpace(getenv("BOB_WHATSAPP_BRIDGE_UDS")),
		runtimeFile: strings.TrimSpace(getenv("BOB_WHATSAPP_RUNTIME_FILE")),
		tokenFile:   strings.TrimSpace(getenv("BOB_WHATSAPP_BRIDGE_TOKEN_FILE")),
		logFile:     strings.TrimSpace(getenv("BOB_WHATSAPP_BRIDGE_LOG_FILE")),
		proxyURL:    strings.TrimSpace(getenv("BOB_WHATSAPP_PROXY")),
		phone:       strings.TrimSpace(getenv("PHONE_NUMBER")),
		qrWeb:       strings.TrimSpace(getenv("BOB_WHATSAPP_QR_WEB")) == "1",
	}
	if rawWait := strings.TrimSpace(getenv("BOB_WHATSAPP_PAIR_SYNC_WAIT")); rawWait != "" {
		dur, err := parseBoundedDuration(rawWait, 60*time.Second)
		if err != nil {
			return cfg, fmt.Errorf("invalid BOB_WHATSAPP_PAIR_SYNC_WAIT %q", rawWait)
		}
		cfg.pairSyncWait = dur
	}
	if cfg.tokenFile == "" {
		cfg.tokenFile = strings.TrimSpace(getenv("WHATSAPP_BRIDGE_TOKEN_FILE"))
	}
	if rawPort := strings.TrimSpace(getenv("BOB_WHATSAPP_PORT")); rawPort != "" {
		port, err := strconv.Atoi(rawPort)
		if err != nil || port < 0 || port > 65535 {
			return cfg, fmt.Errorf("invalid BOB_WHATSAPP_PORT %q", rawPort)
		}
		cfg.port = port
	}

	readValue := func(index *int, flag string) (string, error) {
		if *index+1 >= len(args) {
			return "", fmt.Errorf("flag %s requires a value", flag)
		}
		*index++
		return strings.TrimSpace(args[*index]), nil
	}

	for i := 0; i < len(args); i++ {
		arg := strings.TrimSpace(args[i])
		switch {
		case arg == "":
			continue
		case arg == "--help" || arg == "-help" || arg == "-h":
			cfg.showHelp = true
		case arg == "--version" || arg == "-version" || arg == "-v":
			cfg.showVersion = true
		case arg == "--print-config":
			cfg.printConfig = true
		case arg == "--pair-only":
			cfg.pairOnly = true
		case arg == "--pair-sync-wait":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			dur, err := parseBoundedDuration(val, 60*time.Second)
			if err != nil {
				return cfg, fmt.Errorf("invalid --pair-sync-wait %q", val)
			}
			cfg.pairSyncWait = dur
		case strings.HasPrefix(arg, "--pair-sync-wait="):
			val := strings.TrimSpace(strings.TrimPrefix(arg, "--pair-sync-wait="))
			dur, err := parseBoundedDuration(val, 60*time.Second)
			if err != nil {
				return cfg, fmt.Errorf("invalid --pair-sync-wait %q", val)
			}
			cfg.pairSyncWait = dur
		case arg == "--qr-web":
			cfg.qrWeb = true
		case arg == "--uds":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			cfg.udsPath = val
		case strings.HasPrefix(arg, "--uds="):
			cfg.udsPath = strings.TrimSpace(strings.TrimPrefix(arg, "--uds="))
		case arg == "--store-dir" || arg == "--data-dir":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			if arg == "--data-dir" {
				cfg.storeDir = filepath.Join(val, "store")
			} else {
				cfg.storeDir = val
			}
		case strings.HasPrefix(arg, "--store-dir="):
			cfg.storeDir = strings.TrimSpace(strings.TrimPrefix(arg, "--store-dir="))
		case strings.HasPrefix(arg, "--data-dir="):
			cfg.storeDir = filepath.Join(strings.TrimSpace(strings.TrimPrefix(arg, "--data-dir=")), "store")
		case arg == "--port":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			port, err := strconv.Atoi(val)
			if err != nil || port < 0 || port > 65535 {
				return cfg, fmt.Errorf("invalid --port %q", val)
			}
			cfg.port = port
		case strings.HasPrefix(arg, "--port="):
			val := strings.TrimSpace(strings.TrimPrefix(arg, "--port="))
			port, err := strconv.Atoi(val)
			if err != nil || port < 0 || port > 65535 {
				return cfg, fmt.Errorf("invalid --port %q", val)
			}
			cfg.port = port
		case arg == "--runtime-file":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			cfg.runtimeFile = val
		case strings.HasPrefix(arg, "--runtime-file="):
			cfg.runtimeFile = strings.TrimSpace(strings.TrimPrefix(arg, "--runtime-file="))
		case arg == "--token-file":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			cfg.tokenFile = val
		case strings.HasPrefix(arg, "--token-file="):
			cfg.tokenFile = strings.TrimSpace(strings.TrimPrefix(arg, "--token-file="))
		case arg == "--log-file":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			cfg.logFile = val
		case strings.HasPrefix(arg, "--log-file="):
			cfg.logFile = strings.TrimSpace(strings.TrimPrefix(arg, "--log-file="))
		case arg == "--proxy":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			cfg.proxyURL = val
		case strings.HasPrefix(arg, "--proxy="):
			cfg.proxyURL = strings.TrimSpace(strings.TrimPrefix(arg, "--proxy="))
		case arg == "--phone":
			val, err := readValue(&i, arg)
			if err != nil {
				return cfg, err
			}
			cfg.phone = val
		case strings.HasPrefix(arg, "--phone="):
			cfg.phone = strings.TrimSpace(strings.TrimPrefix(arg, "--phone="))
		case !strings.HasPrefix(arg, "-"):
			cfg.phone = arg
		default:
			return cfg, fmt.Errorf("unknown flag: %s", arg)
		}
	}
	return cfg, nil
}

func parseBridgeArgs(args []string, phoneFromEnvironment string) (string, bool) {
	cfg, err := parseBridgeConfig(args, func(key string) string {
		if key == "PHONE_NUMBER" {
			return phoneFromEnvironment
		}
		return ""
	})
	if err != nil {
		return strings.TrimSpace(phoneFromEnvironment), false
	}
	return cfg.phone, cfg.pairOnly
}

func sqliteFileDSN(dbPath string, wal bool, busyTimeoutMS int) (string, error) {
	absPath, err := filepath.Abs(dbPath)
	if err != nil {
		return "", err
	}
	slashed := filepath.ToSlash(absPath)
	if !strings.HasPrefix(slashed, "/") {
		slashed = "/" + slashed
	}
	uri := &urlpkg.URL{
		Scheme: "file",
		Path:   slashed,
	}
	query := uri.Query()
	query.Add("_time_format", "sqlite")
	query.Add("_pragma", "foreign_keys(1)")
	if busyTimeoutMS > 0 {
		query.Add("_pragma", fmt.Sprintf("busy_timeout(%d)", busyTimeoutMS))
	}
	if wal {
		query.Add("_pragma", "journal_mode(WAL)")
		query.Add("_pragma", "synchronous(NORMAL)")
	}
	uri.RawQuery = query.Encode()
	return uri.String(), nil
}

func sqliteMemoryDSN(name string, foreignKeys bool) string {
	query := urlpkg.Values{}
	query.Set("mode", "memory")
	query.Set("cache", "shared")
	query.Set("_time_format", "sqlite")
	if foreignKeys {
		query.Add("_pragma", "foreign_keys(1)")
	}
	query.Add("_pragma", "busy_timeout(5000)")
	return "file:" + name + "?" + query.Encode()
}

func ensurePrivateDir(path string) error {
	if err := os.MkdirAll(path, 0700); err != nil {
		return err
	}
	if runtime.GOOS != "windows" {
		return os.Chmod(path, 0700)
	}
	return nil
}

func ensurePrivateFile(file *os.File) error {
	if runtime.GOOS != "windows" {
		return file.Chmod(0600)
	}
	return nil
}

func defaultCompanionDisplayName() string {
	switch runtime.GOOS {
	case "windows":
		return "Chrome (Windows)"
	case "darwin":
		return "Chrome (macOS)"
	default:
		return "Chrome (Linux)"
	}
}

func loadBridgeToken(tokenFileFlag string) string {
	for _, envName := range []string{"BOB_WHATSAPP_BRIDGE_TOKEN", "WHATSAPP_BRIDGE_TOKEN"} {
		if token := strings.TrimSpace(os.Getenv(envName)); token != "" {
			return token
		}
	}
	candidates := []string{
		strings.TrimSpace(os.Getenv("BOB_WHATSAPP_BRIDGE_TOKEN_FILE")),
		strings.TrimSpace(os.Getenv("WHATSAPP_BRIDGE_TOKEN_FILE")),
		strings.TrimSpace(tokenFileFlag),
	}
	for _, path := range candidates {
		if path == "" {
			continue
		}
		if tokenBytes, err := os.ReadFile(path); err == nil {
			if token := strings.TrimSpace(string(tokenBytes)); token != "" {
				return token
			}
		}
	}
	return ""
}

func normalizeStorePath(storeDir string) string {
	trimmed := strings.TrimSpace(storeDir)
	if trimmed == "" {
		return ""
	}
	resolved := trimmed
	if abs, err := filepath.Abs(trimmed); err == nil {
		resolved = abs
	}
	if evaluated, err := filepath.EvalSymlinks(resolved); err == nil {
		resolved = evaluated
	} else if parentEval, perr := filepath.EvalSymlinks(filepath.Dir(resolved)); perr == nil {
		resolved = filepath.Join(parentEval, filepath.Base(resolved))
	}
	normalized := filepath.ToSlash(filepath.Clean(resolved))
	if runtime.GOOS == "windows" {
		normalized = strings.ToLower(normalized)
	}
	return normalized
}

func bridgeStoreFingerprint(storeDir string) string {
	normalized := normalizeStorePath(storeDir)
	if normalized == "" {
		return ""
	}
	sum := sha256.Sum256([]byte(normalized))
	return hex.EncodeToString(sum[:8])
}

func writeRuntimeFile(path, addr, storeDir string) error {
	return writeRuntimeFileWithUDS(path, addr, storeDir, "")
}

func writeRuntimeFileWithUDS(path, addr, storeDir, udsPath string) error {
	if strings.TrimSpace(path) == "" {
		return nil
	}
	if err := ensurePrivateDir(filepath.Dir(path)); err != nil {
		return err
	}
	_, portStr, err := net.SplitHostPort(addr)
	if err != nil {
		return err
	}
	port, err := strconv.Atoi(portStr)
	if err != nil {
		return err
	}
	absStore, err := filepath.Abs(storeDir)
	if err != nil {
		absStore = storeDir
	}
	payload := map[string]interface{}{
		"pid":            os.Getpid(),
		"addr":           addr,
		"port":           port,
		"api_base_url":   fmt.Sprintf("http://%s/api", addr),
		"store_dir":      absStore,
		"store_id":       bridgeStoreFingerprint(absStore),
		"bridge":         "bob-whatsapp-mcp",
		"bridge_version": bridgeVersion,
		"started_at":     time.Now().UTC().Format(time.RFC3339),
	}
	if trimmedUDS := strings.TrimSpace(udsPath); trimmedUDS != "" {
		absUDS, err := filepath.Abs(trimmedUDS)
		if err != nil {
			absUDS = trimmedUDS
		}
		payload["uds_path"] = absUDS
	}
	encoded, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		return err
	}
	encoded = append(encoded, '\n')
	tmp, err := os.CreateTemp(filepath.Dir(path), ".bridge-runtime-*")
	if err != nil {
		return err
	}
	tmpPath := tmp.Name()
	defer os.Remove(tmpPath)
	if err := ensurePrivateFile(tmp); err != nil {
		tmp.Close()
		return err
	}
	if _, err := tmp.Write(encoded); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	for attempt := 0; attempt < 5; attempt++ {
		if err := os.Rename(tmpPath, path); err == nil || attempt == 4 {
			return err
		}
		time.Sleep(20 * time.Millisecond)
	}
	return nil
}

func removeRuntimeFile(path string) {
	if strings.TrimSpace(path) != "" {
		_ = os.Remove(path)
	}
}

func removeUDSSocketFile(udsPath string) {
	trimmed := strings.TrimSpace(udsPath)
	if trimmed == "" {
		return
	}
	if info, err := os.Lstat(trimmed); err == nil && info.Mode()&os.ModeSocket != 0 {
		_ = os.Remove(trimmed)
	}
}

func listenUDS(udsPath string) (net.Listener, error) {
	trimmed := strings.TrimSpace(udsPath)
	if trimmed == "" {
		return nil, nil
	}
	if err := ensurePrivateDir(filepath.Dir(trimmed)); err != nil {
		return nil, err
	}
	removeUDSSocketFile(trimmed)
	listener, err := net.Listen("unix", trimmed)
	if err != nil {
		return nil, err
	}
	if runtime.GOOS != "windows" {
		if err := os.Chmod(trimmed, 0600); err != nil {
			_ = listener.Close()
			removeUDSSocketFile(trimmed)
			return nil, err
		}
	}
	return listener, nil
}

func normalizePairingPhone(raw string) (string, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "", nil
	}
	var digits strings.Builder
	for _, r := range trimmed {
		switch {
		case r >= '0' && r <= '9':
			digits.WriteRune(r)
		case r == '+' || r == ' ' || r == '-' || r == '(' || r == ')' || r == '.':
			continue
		default:
			return "", fmt.Errorf("invalid pairing phone number %q: expected international digits (e.g. 15551234567 or +91 98765 43210)", raw)
		}
	}
	cleaned := digits.String()
	if len(cleaned) < 7 || len(cleaned) > 15 {
		return "", fmt.Errorf("invalid pairing phone number %q: expected 7 to 15 international digits", raw)
	}
	return cleaned, nil
}

func openBrowserURL(targetURL string) bool {
	if strings.TrimSpace(targetURL) == "" {
		return false
	}
	if os.Getenv("BOB_WHATSAPP_NO_BROWSER") == "1" || os.Getenv("CI") != "" || os.Getenv("SSH_CONNECTION") != "" || os.Getenv("SSH_TTY") != "" {
		return false
	}
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "darwin":
		cmd = exec.Command("open", targetURL)
	case "windows":
		cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", targetURL)
	default:
		if os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == "" {
			return false
		}
		cmd = exec.Command("xdg-open", targetURL)
	}
	return cmd.Start() == nil
}

type qrWebServer struct {
	mu           sync.RWMutex
	png          []byte
	paired       bool
	failed       bool
	errorMessage string
	seq          int
	updatedAt    time.Time
	pairedSeen   chan struct{}
	seenOnce     sync.Once
	failedSeen   chan struct{}
	failedOnce   sync.Once
	url          string
	server       *http.Server
}

func markScreenSignal(once *sync.Once, ch chan struct{}) {
	if once != nil && ch != nil {
		once.Do(func() {
			close(ch)
		})
	}
}

func waitScreenSignal(ch <-chan struct{}, timeout time.Duration) {
	if ch == nil || timeout <= 0 {
		return
	}
	select {
	case <-ch:
		time.Sleep(150 * time.Millisecond)
	case <-time.After(timeout):
	}
}

func (q *qrWebServer) markPairedServed() {
	if q != nil {
		markScreenSignal(&q.seenOnce, q.pairedSeen)
	}
}

func (q *qrWebServer) markFailedServed() {
	if q != nil {
		markScreenSignal(&q.failedOnce, q.failedSeen)
	}
}

func (q *qrWebServer) WaitPairedScreenServed(timeout time.Duration) {
	if q != nil {
		waitScreenSignal(q.pairedSeen, timeout)
	}
}

func (q *qrWebServer) WaitFailedScreenServed(timeout time.Duration) {
	if q != nil {
		waitScreenSignal(q.failedSeen, timeout)
	}
}

func startQRWebServer() (*qrWebServer, error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	state := &qrWebServer{
		url:        fmt.Sprintf("http://%s/", listener.Addr().String()),
		pairedSeen: make(chan struct{}),
		failedSeen: make(chan struct{}),
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		paired := state.paired
		failed := state.failed
		errMsg := state.errorMessage
		hasQR := len(state.png) > 0
		seq := state.seq
		state.mu.RUnlock()
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		if paired {
			state.markPairedServed()
			_, _ = w.Write([]byte(`<!doctype html><html><head><title>BOB WhatsApp MCP Paired</title></head><body style="font-family:system-ui,-apple-system,sans-serif;max-width:480px;margin:48px auto;text-align:center;color:#0f172a"><div style="border:1px solid #d1fae5;background:#ecfdf5;border-radius:16px;padding:32px"><h2 style="margin-top:0;color:#065f46">WhatsApp Linked Successfully</h2><p>Your linked device is connected to BOB WhatsApp MCP. You may close this browser tab.</p></div></body></html>`))
			return
		}
		if failed {
			state.markFailedServed()
			_, _ = fmt.Fprintf(w, `<!doctype html><html><head><title>BOB WhatsApp MCP Pairing Ended</title></head><body style="font-family:system-ui,-apple-system,sans-serif;max-width:480px;margin:48px auto;text-align:center;color:#0f172a"><div style="border:1px solid #fed7aa;background:#fff7ed;border-radius:16px;padding:32px"><h2 style="margin-top:0;color:#9a3412">QR Pairing Session Ended</h2><p>%s</p><p style="font-size:13px;color:#64748b">Run <code>bob-whatsapp pair --web</code> again when ready to link.</p></div></body></html>`, html.EscapeString(errMsg))
			return
		}
		imgHTML := `<p id="qr-status" style="color:#475569">Generating WhatsApp pairing QR code...</p><img id="qr-img" src="" alt="WhatsApp QR Code" style="display:none;width:320px;height:320px;image-rendering:pixelated;border:16px solid #fff;border-radius:12px;box-shadow:0 4px 20px rgba(0,0,0,0.12);margin:12px auto"/>`
		if hasQR {
			imgHTML = fmt.Sprintf(`<p id="qr-status" style="color:#0f766e;font-weight:500">QR ready — scan with your phone camera (auto-refreshes smoothly)</p><img id="qr-img" src="/qr.png?v=%d" alt="WhatsApp QR Code" style="display:block;width:320px;height:320px;image-rendering:pixelated;border:16px solid #fff;border-radius:12px;box-shadow:0 4px 20px rgba(0,0,0,0.12);margin:12px auto"/>`, seq)
		}
		_, _ = fmt.Fprintf(w, `<!doctype html><html><head><title>BOB WhatsApp MCP Pairing</title><noscript><meta http-equiv="refresh" content="2"></noscript></head><body style="font-family:system-ui,-apple-system,sans-serif;max-width:540px;margin:36px auto;text-align:center;color:#0f172a;padding:0 16px"><div id="card" style="border:1px solid #e2e8f0;border-radius:16px;padding:28px;background:#fff;box-shadow:0 8px 30px rgba(15,23,42,0.06)"><h2 style="margin-top:0">BOB WhatsApp MCP — Link Device</h2><p style="color:#334155">On your phone, open <strong>WhatsApp → Settings → Linked Devices → Link a Device</strong> and scan:</p><div id="qr-stage">%s</div><p style="font-size:13px;color:#64748b;margin-bottom:0">Local-only server on <code>127.0.0.1</code>. Auto-renews up to 10 minutes until linked.</p></div><script>(function(){var seq=%d,misses=0;function showEnded(title,msg){var card=document.getElementById('card');card.innerHTML='';var box=document.createElement('div');box.style.cssText='background:#fff7ed;border:1px solid #fed7aa;border-radius:12px;padding:24px';var h=document.createElement('h2');h.style.cssText='margin-top:0;color:#9a3412';h.textContent=title;var p=document.createElement('p');p.textContent=msg;var hint=document.createElement('p');hint.style.cssText='font-size:13px;color:#64748b;margin-bottom:0';hint.textContent='Run bob-whatsapp pair --web again when ready to link.';box.appendChild(h);box.appendChild(p);box.appendChild(hint);card.appendChild(box);}async function poll(){try{var r=await fetch('/qr/status',{cache:'no-store'});if(!r.ok)return;misses=0;var d=await r.json();if(d.paired){document.getElementById('card').innerHTML='<div style="background:#ecfdf5;border-radius:12px;padding:24px"><h2 style="margin-top:0;color:#065f46">WhatsApp Linked Successfully</h2><p>Your linked device is connected to BOB WhatsApp MCP. You may close this browser tab.</p></div>';return;}if(d.failed){showEnded('QR Pairing Session Ended',d.error||'Session timed out before scanning.');return;}if(d.has_qr&&d.seq!==seq){seq=d.seq;var img=document.getElementById('qr-img');var st=document.getElementById('qr-status');if(img){img.src='/qr.png?v='+seq;img.style.display='block';}if(st){st.textContent='QR ready — scan with your phone camera (refresh #'+seq+')';st.style.color='#0f766e';st.style.fontWeight='500';}}}catch(_e){misses++;if(misses>=4){showEnded('QR Pairing Server Closed','This pairing session expired or was stopped.');return;}}setTimeout(poll,500);}setTimeout(poll,500);})();</script></body></html>`, imgHTML, seq)
	})
	mux.HandleFunc("/qr/status", func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		paired := state.paired
		failed := state.failed
		errMsg := state.errorMessage
		hasQR := len(state.png) > 0
		seq := state.seq
		updatedAt := ""
		if !state.updatedAt.IsZero() {
			updatedAt = state.updatedAt.UTC().Format(time.RFC3339)
		}
		state.mu.RUnlock()
		if paired {
			state.markPairedServed()
		}
		if failed {
			state.markFailedServed()
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"paired":     paired,
			"failed":     failed,
			"error":      errMsg,
			"has_qr":     hasQR,
			"seq":        seq,
			"updated_at": updatedAt,
		})
	})
	mux.HandleFunc("/qr.png", func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		png := append([]byte(nil), state.png...)
		state.mu.RUnlock()
		if len(png) == 0 {
			http.Error(w, "QR code not ready yet", http.StatusNotFound)
			return
		}
		w.Header().Set("Content-Type", "image/png")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(png)
	})
	state.server = &http.Server{
		Handler:           mux,
		ReadHeaderTimeout: 5 * time.Second,
	}
	go func() {
		if err := state.server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
			_ = err
		}
	}()
	return state, nil
}

func (q *qrWebServer) UpdateCode(code string) error {
	encoded, err := qr.Encode(code, qr.L)
	if err != nil {
		return err
	}
	encoded.Scale = 8
	png := encoded.PNG()
	q.mu.Lock()
	q.png = png
	q.seq++
	q.updatedAt = time.Now().UTC()
	q.mu.Unlock()
	return nil
}

func (q *qrWebServer) MarkPaired() {
	q.mu.Lock()
	q.paired = true
	q.failed = false
	q.errorMessage = ""
	q.png = nil
	q.updatedAt = time.Now().UTC()
	q.mu.Unlock()
}

func (q *qrWebServer) MarkFailed(reason string) {
	if q == nil {
		return
	}
	q.mu.Lock()
	q.failed = true
	q.errorMessage = strings.TrimSpace(reason)
	q.png = nil
	q.updatedAt = time.Now().UTC()
	q.mu.Unlock()
}

func (q *qrWebServer) Close() {
	if q == nil || q.server == nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	_ = q.server.Shutdown(ctx)
}

var activeBridgeLogSink atomic.Pointer[rotatingLogSink]

type rotatingLogSink struct {
	mu       sync.Mutex
	path     string
	maxBytes int64
	size     int64
	file     *os.File
}

func openRotatingLogSink(path string, maxBytes int64) (*rotatingLogSink, error) {
	trimmed := strings.TrimSpace(path)
	if trimmed == "" {
		return nil, nil
	}
	if maxBytes <= 0 {
		maxBytes = defaultMaxLogBytes
	}
	if err := ensurePrivateDir(filepath.Dir(trimmed)); err != nil {
		return nil, err
	}
	sink := &rotatingLogSink{path: trimmed, maxBytes: maxBytes}
	if err := sink.openOrRotateLocked(); err != nil {
		return nil, err
	}
	return sink, nil
}

func (s *rotatingLogSink) openOrRotateLocked() error {
	if s.file != nil {
		_ = s.file.Close()
		s.file = nil
	}
	if info, err := os.Stat(s.path); err == nil && info.Size() >= s.maxBytes {
		_ = os.Rename(s.path, s.path+".1")
	}
	file, err := os.OpenFile(s.path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		return err
	}
	_ = ensurePrivateFile(file)
	var size int64
	if info, err := file.Stat(); err == nil {
		size = info.Size()
	}
	s.file = file
	s.size = size
	return nil
}

func (s *rotatingLogSink) WriteLine(line string) {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.file == nil {
		return
	}
	if !strings.HasSuffix(line, "\n") {
		line += "\n"
	}
	if s.size+int64(len(line)) > s.maxBytes {
		if err := s.openOrRotateLocked(); err != nil {
			return
		}
	}
	if n, err := s.file.WriteString(line); err == nil {
		s.size += int64(n)
	}
}

func (s *rotatingLogSink) Close() error {
	if s == nil {
		return nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.file != nil {
		err := s.file.Close()
		s.file = nil
		return err
	}
	return nil
}

type rotatingWALogger struct {
	sink     *rotatingLogSink
	module   string
	minLevel int
}

func waLogLevelRank(level string) int {
	switch strings.ToUpper(strings.TrimSpace(level)) {
	case "DEBUG":
		return 0
	case "INFO":
		return 1
	case "WARN":
		return 2
	case "ERROR":
		return 3
	default:
		return 2
	}
}

func (l *rotatingWALogger) log(level string, rank int, msg string, args ...any) {
	if rank < l.minLevel || l.sink == nil {
		return
	}
	ts := time.Now().Format("15:04:05.000")
	l.sink.WriteLine(fmt.Sprintf("%s [%s %s] %s", ts, l.module, level, fmt.Sprintf(msg, args...)))
}

func (l *rotatingWALogger) Warnf(msg string, args ...any)  { l.log("WARN", 2, msg, args...) }
func (l *rotatingWALogger) Errorf(msg string, args ...any) { l.log("ERROR", 3, msg, args...) }
func (l *rotatingWALogger) Infof(msg string, args ...any)  { l.log("INFO", 1, msg, args...) }
func (l *rotatingWALogger) Debugf(msg string, args ...any) { l.log("DEBUG", 0, msg, args...) }
func (l *rotatingWALogger) Sub(module string) waLog.Logger {
	return &rotatingWALogger{sink: l.sink, module: l.module + "/" + module, minLevel: l.minLevel}
}

func newBridgeLogger(sink *rotatingLogSink, module, minLevel string) waLog.Logger {
	if sink == nil {
		return waLog.Stdout(module, minLevel, true)
	}
	return &rotatingWALogger{sink: sink, module: module, minLevel: waLogLevelRank(minLevel)}
}
