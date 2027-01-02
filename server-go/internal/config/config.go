package config

import (
	"bufio"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"strconv"
	"strings"
	"time"
)

// Config holds all runtime settings loaded from environment variables (and optional .env file).
type Config struct {
	Host         string
	Port         int
	BridgeAPIKey string

	ClientKeysFile          string
	ClientRequestsPerMinute int

	MinRequestInterval   time.Duration
	CacheTTL             time.Duration
	MaxQueueSize         int
	PsyNetRequestTimeout time.Duration

	RateLimitCooldown time.Duration
	AuthErrorCooldown time.Duration

	EpicSessionFile        string
	EpicAuthCode           string
	SessionRefreshInterval time.Duration
	AllowedPlayersFile     string

	RLGameVersion string
	RLFeatureSet  string
	RLBuildSecret string

	LogLevel  slog.Level
	LogFormat string
}

// ListenAddr returns the host:port address for net/http.
func (c Config) ListenAddr() string {
	return fmt.Sprintf("%s:%d", c.Host, c.Port)
}

// LoadDotEnv reads key=value pairs from path into the process environment
// without overwriting variables that are already set. Missing files are ignored.
func LoadDotEnv(path string) error {
	f, err := os.Open(path)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return fmt.Errorf("open env file %q: %w", path, err)
	}
	defer f.Close()

	scanner := bufio.NewScanner(f)
	lineNo := 0
	for scanner.Scan() {
		lineNo++
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		line = strings.TrimPrefix(line, "export ")
		eq := strings.IndexByte(line, '=')
		if eq <= 0 {
			return fmt.Errorf("invalid syntax in %s:%d", path, lineNo)
		}
		key := strings.TrimSpace(line[:eq])
		val := strings.TrimSpace(line[eq+1:])
		if len(val) >= 2 {
			if (val[0] == '"' && val[len(val)-1] == '"') || (val[0] == '\'' && val[len(val)-1] == '\'') {
				val = val[1 : len(val)-1]
			}
		}
		if key == "" {
			continue
		}
		if _, exists := os.LookupEnv(key); !exists {
			_ = os.Setenv(key, val)
		}
	}
	if err := scanner.Err(); err != nil {
		return fmt.Errorf("read env file %q: %w", path, err)
	}
	return nil
}

// Load reads configuration from environment variables.
// Set requireAPIKey to false for interactive auth helper commands (-auth-device / -auth-code).
func Load(requireAPIKey bool) (Config, error) {
	cfg := Config{
		Host:            getEnvString("HOST", "127.0.0.1"),
		BridgeAPIKey:    strings.TrimSpace(os.Getenv("BRIDGE_API_KEY")),
		ClientKeysFile:     strings.TrimSpace(os.Getenv("CLIENT_KEYS_FILE")),
		EpicSessionFile:    getEnvString("EPIC_SESSION_FILE", "./data/epic_session.json"),
		EpicAuthCode:       strings.TrimSpace(os.Getenv("EPIC_AUTH_CODE")),
		AllowedPlayersFile: strings.TrimSpace(os.Getenv("ALLOWED_PLAYERS_FILE")),
		RLGameVersion:      strings.TrimSpace(os.Getenv("RL_GAME_VERSION")),
		RLFeatureSet:    strings.TrimSpace(os.Getenv("RL_FEATURE_SET")),
		RLBuildSecret:   strings.TrimSpace(os.Getenv("RL_BUILD_SECRET")),
		LogFormat:       strings.ToLower(getEnvString("LOG_FORMAT", "text")),
	}

	var err error
	if cfg.Port, err = getEnvInt("PORT", 8080, 1, 65535); err != nil {
		return Config{}, err
	}

	minIntervalMs, err := getEnvInt("MIN_REQUEST_INTERVAL_MS", 2000, 100, 60000)
	if err != nil {
		return Config{}, err
	}
	cfg.MinRequestInterval = time.Duration(minIntervalMs) * time.Millisecond

	cacheTTLSec, err := getEnvInt("CACHE_TTL_SECONDS", 25, 1, 3600)
	if err != nil {
		return Config{}, err
	}
	cfg.CacheTTL = time.Duration(cacheTTLSec) * time.Second

	if cfg.MaxQueueSize, err = getEnvInt("MAX_QUEUE_SIZE", 50, 1, 1000); err != nil {
		return Config{}, err
	}

	reqTimeoutSec, err := getEnvInt("PSYNET_REQUEST_TIMEOUT_SECONDS", 10, 1, 60)
	if err != nil {
		return Config{}, err
	}
	cfg.PsyNetRequestTimeout = time.Duration(reqTimeoutSec) * time.Second

	rlCooldownSec, err := getEnvInt("RATE_LIMIT_COOLDOWN_SECONDS", 300, 10, 86400)
	if err != nil {
		return Config{}, err
	}
	cfg.RateLimitCooldown = time.Duration(rlCooldownSec) * time.Second

	authCooldownSec, err := getEnvInt("AUTH_ERROR_COOLDOWN_SECONDS", 600, 10, 86400)
	if err != nil {
		return Config{}, err
	}
	cfg.AuthErrorCooldown = time.Duration(authCooldownSec) * time.Second

	if cfg.ClientRequestsPerMinute, err = getEnvInt("CLIENT_REQUESTS_PER_MINUTE", 20, 0, 10000); err != nil {
		return Config{}, err
	}

	refreshHours, err := getEnvInt("SESSION_REFRESH_INTERVAL_HOURS", 6, 1, 168)
	if err != nil {
		return Config{}, err
	}
	cfg.SessionRefreshInterval = time.Duration(refreshHours) * time.Hour

	cfg.LogLevel, err = parseLogLevel(getEnvString("LOG_LEVEL", "info"))
	if err != nil {
		return Config{}, err
	}

	if cfg.LogFormat != "text" && cfg.LogFormat != "json" {
		return Config{}, fmt.Errorf("LOG_FORMAT must be 'text' or 'json', got %q", cfg.LogFormat)
	}

	if requireAPIKey {
		if cfg.BridgeAPIKey == "" && cfg.ClientKeysFile == "" {
			return Config{}, errors.New("set CLIENT_KEYS_FILE or BRIDGE_API_KEY (in .env or environment)")
		}
		if cfg.BridgeAPIKey != "" && len(cfg.BridgeAPIKey) < 16 {
			return Config{}, errors.New("BRIDGE_API_KEY must be at least 16 characters long")
		}
	}

	return cfg, nil
}

func getEnvString(key, fallback string) string {
	val := strings.TrimSpace(os.Getenv(key))
	if val == "" {
		return fallback
	}
	return val
}

func getEnvInt(key string, fallback, minVal, maxVal int) (int, error) {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback, nil
	}
	v, err := strconv.Atoi(raw)
	if err != nil {
		return 0, fmt.Errorf("%s must be an integer, got %q", key, raw)
	}
	if v < minVal || v > maxVal {
		return 0, fmt.Errorf("%s must be between %d and %d, got %d", key, minVal, maxVal, v)
	}
	return v, nil
}

func parseLogLevel(raw string) (slog.Level, error) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "debug":
		return slog.LevelDebug, nil
	case "info", "":
		return slog.LevelInfo, nil
	case "warn", "warning":
		return slog.LevelWarn, nil
	case "error":
		return slog.LevelError, nil
	default:
		return slog.LevelInfo, fmt.Errorf("invalid LOG_LEVEL %q (expected debug, info, warn, error)", raw)
	}
}
