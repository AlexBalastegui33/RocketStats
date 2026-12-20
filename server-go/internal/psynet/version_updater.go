package psynet

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

const (
	// DefaultRLAPIPsyNetSourceURL is the upstream dank/rlapi file that holds
	// the live Rocket League gameVersion, featureSet, and buildSecret constants.
	DefaultRLAPIPsyNetSourceURL = "https://raw.githubusercontent.com/dank/rlapi/main/psynet.go"

	// DefaultVersionRetryInterval is how often to re-check GitHub when a Rocket League
	// patch drops before dank/rlapi has published the updated constants.
	DefaultVersionRetryInterval = 2 * time.Hour
)

// BuildInfo holds the three Rocket League client constants required by PsyNet AuthPlayer.
type BuildInfo struct {
	GameVersion string
	FeatureSet  string
	BuildSecret string
}

// Equal reports whether two BuildInfo snapshots contain identical values.
func (b BuildInfo) Equal(other BuildInfo) bool {
	return b.GameVersion == other.GameVersion &&
		b.FeatureSet == other.FeatureSet &&
		b.BuildSecret == other.BuildSecret
}

// Valid reports whether all three required fields are non-empty.
func (b BuildInfo) Valid() bool {
	return strings.TrimSpace(b.GameVersion) != "" &&
		strings.TrimSpace(b.FeatureSet) != "" &&
		strings.TrimSpace(b.BuildSecret) != ""
}

var (
	reGameVersion = regexp.MustCompile(`(?m)^\s*gameVersion\s*=\s*"([^"]+)"`)
	reFeatureSet  = regexp.MustCompile(`(?m)^\s*featureSet\s*=\s*"([^"]+)"`)
	reBuildSecret = regexp.MustCompile(`(?m)^\s*buildSecret\s*=\s*"([^"]+)"`)
)

// ParseBuildInfoFromSource extracts gameVersion, featureSet, and buildSecret from rlapi's psynet.go.
func ParseBuildInfoFromSource(src string) (BuildInfo, error) {
	gv := reGameVersion.FindStringSubmatch(src)
	fs := reFeatureSet.FindStringSubmatch(src)
	bs := reBuildSecret.FindStringSubmatch(src)
	if len(gv) < 2 || len(fs) < 2 || len(bs) < 2 {
		return BuildInfo{}, errors.New("could not find gameVersion, featureSet, and buildSecret in upstream psynet.go")
	}
	info := BuildInfo{
		GameVersion: strings.TrimSpace(gv[1]),
		FeatureSet:  strings.TrimSpace(fs[1]),
		BuildSecret: strings.TrimSpace(bs[1]),
	}
	if !info.Valid() {
		return BuildInfo{}, errors.New("parsed build info contains empty fields")
	}
	return info, nil
}

// FetchLatestBuildInfo downloads and parses the latest Rocket League build constants from GitHub.
func FetchLatestBuildInfo(ctx context.Context, client *http.Client, sourceURL string) (BuildInfo, error) {
	if strings.TrimSpace(sourceURL) == "" {
		sourceURL = DefaultRLAPIPsyNetSourceURL
	}
	if client == nil {
		client = &http.Client{Timeout: 15 * time.Second}
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, sourceURL, nil)
	if err != nil {
		return BuildInfo{}, fmt.Errorf("create request: %w", err)
	}
	req.Header.Set("User-Agent", "rocketstats-bridge-version-updater/1.0")

	resp, err := client.Do(req)
	if err != nil {
		return BuildInfo{}, fmt.Errorf("fetch %s: %w", sourceURL, err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return BuildInfo{}, fmt.Errorf("unexpected HTTP status %d from %s", resp.StatusCode, sourceURL)
	}

	// Bound read to 1 MiB to avoid unbounded memory usage.
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return BuildInfo{}, fmt.Errorf("read response body: %w", err)
	}

	return ParseBuildInfoFromSource(string(body))
}

// PersistBuildInfoToEnv updates RL_GAME_VERSION, RL_FEATURE_SET, and RL_BUILD_SECRET inside
// envPath while preserving all existing keys, comments, and restricted 0600 permissions.
func PersistBuildInfoToEnv(envPath string, info BuildInfo) error {
	if strings.TrimSpace(envPath) == "" {
		return nil
	}
	if !info.Valid() {
		return errors.New("cannot persist invalid build info")
	}

	updates := map[string]string{
		"RL_GAME_VERSION": info.GameVersion,
		"RL_FEATURE_SET":  info.FeatureSet,
		"RL_BUILD_SECRET": info.BuildSecret,
	}
	seen := make(map[string]bool, len(updates))

	var lines []string
	data, err := os.ReadFile(envPath)
	if err != nil {
		if !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("read env file %q: %w", envPath, err)
		}
	} else {
		rawLines := strings.Split(strings.ReplaceAll(string(data), "\r\n", "\n"), "\n")
		for i, line := range rawLines {
			// Avoid duplicating trailing empty line produced by Split on trailing newline.
			if i == len(rawLines)-1 && line == "" {
				continue
			}
			trimmed := strings.TrimSpace(line)
			if trimmed == "" || strings.HasPrefix(trimmed, "#") {
				lines = append(lines, line)
				continue
			}
			clean := strings.TrimPrefix(trimmed, "export ")
			eq := strings.IndexByte(clean, '=')
			if eq > 0 {
				key := strings.TrimSpace(clean[:eq])
				if newVal, ok := updates[key]; ok {
					prefix := ""
					if strings.HasPrefix(trimmed, "export ") {
						prefix = "export "
					}
					lines = append(lines, fmt.Sprintf("%s%s=%s", prefix, key, newVal))
					seen[key] = true
					continue
				}
			}
			lines = append(lines, line)
		}
	}

	for _, key := range []string{"RL_GAME_VERSION", "RL_FEATURE_SET", "RL_BUILD_SECRET"} {
		if !seen[key] {
			lines = append(lines, fmt.Sprintf("%s=%s", key, updates[key]))
		}
	}

	content := strings.Join(lines, "\n") + "\n"
	dir := filepath.Dir(envPath)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("mkdir %q: %w", dir, err)
	}

	tmpPath := envPath + ".tmp"
	if err := os.WriteFile(tmpPath, []byte(content), 0o600); err != nil {
		return fmt.Errorf("write temp env file: %w", err)
	}
	if err := os.Chmod(tmpPath, 0o600); err != nil {
		_ = os.Remove(tmpPath)
		return fmt.Errorf("chmod temp env file: %w", err)
	}
	if err := os.Rename(tmpPath, envPath); err != nil {
		// On Windows os.Rename can fail if destination exists; fall back to direct overwrite.
		if writeErr := os.WriteFile(envPath, []byte(content), 0o600); writeErr != nil {
			_ = os.Remove(tmpPath)
			return fmt.Errorf("replace env file %q: %w", envPath, writeErr)
		}
		_ = os.Remove(tmpPath)
	}
	return nil
}

// BuildInfoTarget is implemented by RLAPIClient to support live hot-updating of Rocket League
// build constants without restarting the process.
type BuildInfoTarget interface {
	ActiveBuildInfo() BuildInfo
	ApplyBuildInfo(info BuildInfo)
	Reconnect(ctx context.Context) error
}

// VersionAutoUpdaterConfig configures automatic recovery from Rocket League game patches.
type VersionAutoUpdaterConfig struct {
	Target        BuildInfoTarget
	EnvFilePath   string
	SourceURL     string
	RetryInterval time.Duration
	HTTPClient    *http.Client
	OnUpdated     func(info BuildInfo)
	Logger        *slog.Logger
}

// VersionAutoUpdater checks dank/rlapi on GitHub immediately when VersionMismatch occurs,
// applies & persists updated build constants automatically, and retries every 2 hours
// until the patch constants are published.
type VersionAutoUpdater struct {
	target        BuildInfoTarget
	envFilePath   string
	sourceURL     string
	retryInterval time.Duration
	httpClient    *http.Client
	onUpdated     func(info BuildInfo)
	logger        *slog.Logger

	parentCtx context.Context
	cancelAll context.CancelFunc

	mu      sync.Mutex
	running bool
	closed  bool
	wg      sync.WaitGroup
}

// NewVersionAutoUpdater constructs a VersionAutoUpdater bound to parentCtx.
func NewVersionAutoUpdater(parentCtx context.Context, cfg VersionAutoUpdaterConfig) *VersionAutoUpdater {
	if parentCtx == nil {
		parentCtx = context.Background()
	}
	ctx, cancel := context.WithCancel(parentCtx)

	sourceURL := strings.TrimSpace(cfg.SourceURL)
	if sourceURL == "" {
		sourceURL = DefaultRLAPIPsyNetSourceURL
	}
	retryInterval := cfg.RetryInterval
	if retryInterval <= 0 {
		retryInterval = DefaultVersionRetryInterval
	}
	logger := cfg.Logger
	if logger == nil {
		logger = slog.Default()
	}
	httpClient := cfg.HTTPClient
	if httpClient == nil {
		httpClient = &http.Client{Timeout: 15 * time.Second}
	}

	return &VersionAutoUpdater{
		target:        cfg.Target,
		envFilePath:   cfg.EnvFilePath,
		sourceURL:     sourceURL,
		retryInterval: retryInterval,
		httpClient:    httpClient,
		onUpdated:     cfg.OnUpdated,
		logger:        logger,
		parentCtx:     ctx,
		cancelAll:     cancel,
	}
}

// NotifyVersionMismatch triggers an immediate GitHub check on the first mismatch
// and keeps checking every RetryInterval (default 2h) until resolved.
func (u *VersionAutoUpdater) NotifyVersionMismatch() {
	if u == nil || u.target == nil {
		return
	}

	u.mu.Lock()
	if u.closed || u.running {
		u.mu.Unlock()
		return
	}
	u.running = true
	u.wg.Add(1)
	u.mu.Unlock()

	go u.runLoop()
}

// Close cancels any active 2h polling goroutine and waits for it to exit cleanly.
func (u *VersionAutoUpdater) Close() {
	if u == nil {
		return
	}
	u.mu.Lock()
	u.closed = true
	u.mu.Unlock()

	u.cancelAll()
	u.wg.Wait()
}

func (u *VersionAutoUpdater) runLoop() {
	defer func() {
		u.mu.Lock()
		u.running = false
		u.mu.Unlock()
		u.wg.Done()
	}()

	u.logger.Info("version mismatch detected; checking dank/rlapi on GitHub for updated Rocket League build info",
		slog.String("source_url", u.sourceURL),
		slog.Duration("retry_interval", u.retryInterval),
	)

	// 1. Check immediately on first VersionMismatch.
	if u.tryUpdateOnce() {
		return
	}

	// 2. Repeat every 2 hours until new build constants are published & accepted by PsyNet.
	ticker := time.NewTicker(u.retryInterval)
	defer ticker.Stop()

	for {
		select {
		case <-u.parentCtx.Done():
			return
		case <-ticker.C:
			u.logger.Info("re-checking dank/rlapi on GitHub for updated Rocket League build info",
				slog.String("source_url", u.sourceURL),
			)
			if u.tryUpdateOnce() {
				return
			}
		}
	}
}

func (u *VersionAutoUpdater) tryUpdateOnce() bool {
	fetchCtx, cancelFetch := context.WithTimeout(u.parentCtx, 15*time.Second)
	latest, err := FetchLatestBuildInfo(fetchCtx, u.httpClient, u.sourceURL)
	cancelFetch()
	if err != nil {
		u.logger.Warn("failed to fetch Rocket League build info from GitHub; will retry later",
			slog.Duration("next_retry_in", u.retryInterval),
			slog.Any("err", err),
		)
		return false
	}

	current := u.target.ActiveBuildInfo()
	if latest.Equal(current) {
		u.logger.Info("upstream dank/rlapi still has the same Rocket League version; waiting for repo update",
			slog.String("game_version", current.GameVersion),
			slog.Duration("next_retry_in", u.retryInterval),
		)
		return false
	}

	u.logger.Info("new Rocket League build info found in dank/rlapi; applying automatically",
		slog.String("old_game_version", current.GameVersion),
		slog.String("new_game_version", latest.GameVersion),
		slog.String("new_feature_set", latest.FeatureSet),
	)

	u.target.ApplyBuildInfo(latest)

	if u.envFilePath != "" {
		if persistErr := PersistBuildInfoToEnv(u.envFilePath, latest); persistErr != nil {
			u.logger.Warn("failed to persist updated Rocket League build info to .env",
				slog.String("env_file", u.envFilePath),
				slog.Any("err", persistErr),
			)
		} else {
			u.logger.Info("persisted updated Rocket League build info to .env",
				slog.String("env_file", u.envFilePath),
			)
		}
	}

	reconnCtx, cancelReconn := context.WithTimeout(u.parentCtx, 20*time.Second)
	reconnErr := u.target.Reconnect(reconnCtx)
	cancelReconn()
	if reconnErr != nil {
		classified := ClassifyError(reconnErr)
		u.logger.Warn("reconnect after auto-updating build info failed; will keep checking",
			slog.String("error_kind", string(classified.Kind)),
			slog.Duration("next_retry_in", u.retryInterval),
			slog.Any("err", reconnErr),
		)
		return false
	}

	u.logger.Info("PsyNet reconnected successfully with updated Rocket League build info",
		slog.String("game_version", latest.GameVersion),
		slog.String("feature_set", latest.FeatureSet),
	)
	if u.onUpdated != nil {
		u.onUpdated(latest)
	}
	return true
}
