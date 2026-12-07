package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	urlpkg "net/url"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"

	_ "modernc.org/sqlite"
	"rsc.io/qr"
)

const (
	sqliteDriverName = "sqlite"
	bridgeVersion    = "0.1.0"
)

type bridgeConfig struct {
	storeDir    string
	port        int
	udsPath     string
	runtimeFile string
	tokenFile   string
	proxyURL    string
	phone       string
	pairOnly    bool
	qrWeb       bool
	showVersion bool
	showHelp    bool
	printConfig bool
}

func bridgeUsageText() string {
	return `BOB WhatsApp Bridge (` + bridgeVersion + `) — Pure-Go WhatsApp Web multidevice daemon

Usage:
  whatsapp-bridge [flags] [phone_number]

Flags:
  --store-dir <dir>       Session & messages SQLite store directory (env: BOB_WHATSAPP_STORE_DIR)
  --data-dir <dir>        Base data directory (uses <dir>/store; env: BOB_WHATSAPP_DATA_DIR)
  --port <port>           Loopback TCP port for HTTP API (default 8080; env: BOB_WHATSAPP_PORT)
  --uds <socket_path>     Optional Unix domain socket path for token-authenticated IPC (env: BOB_WHATSAPP_BRIDGE_UDS)
  --runtime-file <path>   Runtime metadata JSON file path (env: BOB_WHATSAPP_RUNTIME_FILE)
  --token-file <path>     Shared bearer token file path (env: BOB_WHATSAPP_BRIDGE_TOKEN_FILE)
  --proxy <url>           HTTP/SOCKS5 proxy URL (env: BOB_WHATSAPP_PROXY)
  --phone <number>        Pair via 8-digit phone link code instead of QR
  --qr-web                Serve local pairing QR web page on loopback
  --pair-only             Exit cleanly after pairing succeeds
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

func parseBridgeConfig(args []string, getenv func(string) string) (bridgeConfig, error) {
	cfg := bridgeConfig{
		storeDir:    defaultStoreDir(getenv),
		port:        8080,
		udsPath:     strings.TrimSpace(getenv("BOB_WHATSAPP_BRIDGE_UDS")),
		runtimeFile: strings.TrimSpace(getenv("BOB_WHATSAPP_RUNTIME_FILE")),
		tokenFile:   strings.TrimSpace(getenv("BOB_WHATSAPP_BRIDGE_TOKEN_FILE")),
		proxyURL:    strings.TrimSpace(getenv("BOB_WHATSAPP_PROXY")),
		phone:       strings.TrimSpace(getenv("PHONE_NUMBER")),
		qrWeb:       strings.TrimSpace(getenv("BOB_WHATSAPP_QR_WEB")) == "1",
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

type qrWebServer struct {
	mu     sync.RWMutex
	png    []byte
	paired bool
	url    string
	server *http.Server
}

func startQRWebServer() (*qrWebServer, error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	state := &qrWebServer{
		url: fmt.Sprintf("http://%s/", listener.Addr().String()),
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		paired := state.paired
		hasQR := len(state.png) > 0
		state.mu.RUnlock()
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		if paired {
			_, _ = w.Write([]byte(`<!doctype html><html><body style="font-family:system-ui;max-width:480px;margin:48px auto;text-align:center"><h2>BOB WhatsApp MCP Paired</h2><p>Your linked device is connected. You may close this browser tab.</p></body></html>`))
			return
		}
		img := `<p>Waiting for WhatsApp pairing QR code...</p>`
		if hasQR {
			img = `<img src="/qr.png" alt="WhatsApp QR Code" style="width:320px;height:320px;image-rendering:pixelated;border:12px solid #fff;box-shadow:0 4px 20px rgba(0,0,0,0.12)"/>`
		}
		_, _ = fmt.Fprintf(w, `<!doctype html><html><head><meta http-equiv="refresh" content="2"><title>BOB WhatsApp MCP Pairing</title></head><body style="font-family:system-ui;max-width:520px;margin:40px auto;text-align:center"><h2>BOB WhatsApp MCP — Link Device</h2><p>Open WhatsApp on your phone → <strong>Settings → Linked Devices → Link a Device</strong> and scan:</p>%s</body></html>`, img)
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
	q.mu.Unlock()
	return nil
}

func (q *qrWebServer) MarkPaired() {
	q.mu.Lock()
	q.paired = true
	q.png = nil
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
