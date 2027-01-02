package httpapi

import (
	"bufio"
	"log/slog"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/dank/rlapi"
)

// Allowlist enforces an optional hot-reloading whitelist of permitted player IDs.
// When path is empty, allowlist enforcement is disabled (all authenticated requests pass).
type Allowlist struct {
	path   string
	logger *slog.Logger

	mu       sync.RWMutex
	modTime  time.Time
	size     int64
	loaded   bool
	entries  map[string]struct{}
	byPlatID map[string]struct{}
}

// NewAllowlist creates a hot-reloading allowlist backed by a plain-text file.
// Pass an empty path to disable allowlist filtering.
func NewAllowlist(path string, logger *slog.Logger) *Allowlist {
	if logger == nil {
		logger = slog.Default()
	}
	a := &Allowlist{
		path:     strings.TrimSpace(path),
		logger:   logger,
		entries:  make(map[string]struct{}),
		byPlatID: make(map[string]struct{}),
	}
	if a.path != "" {
		a.reloadIfChanged()
	}
	return a
}

// Enabled reports whether allowlist filtering is active.
func (a *Allowlist) Enabled() bool {
	return a != nil && a.path != ""
}

// Count returns the number of currently loaded allowlist rules.
func (a *Allowlist) Count() int {
	if !a.Enabled() {
		return 0
	}
	a.reloadIfChanged()
	a.mu.RLock()
	defer a.mu.RUnlock()
	return len(a.entries) + len(a.byPlatID)
}

// Allow returns true if the requested player is permitted by the allowlist.
// Supported line formats in ALLOWED_PLAYERS_FILE (case-insensitive, # comments allowed):
//   - 76561199047811285                (raw ID, any platform)
//   - steam:76561199047811285          (platform:id)
//   - epic:82bb4d471e9a4c5d850da0dad8fb7006
//   - Steam|76561199047811285|0        (PsyNet PlayerID format)
//
// Usernames are not accepted: the client sends its own, so anyone could claim an allowed one.
func (a *Allowlist) Allow(platform rlapi.Platform, playerID string) bool {
	if !a.Enabled() {
		return true
	}
	a.reloadIfChanged()

	platLower := strings.ToLower(strings.TrimSpace(string(platform)))
	idLower := strings.ToLower(strings.TrimSpace(playerID))
	platIDKey := platLower + ":" + idLower

	a.mu.RLock()
	defer a.mu.RUnlock()

	if !a.loaded {
		// Fail closed if the configured allowlist file is missing or unreadable.
		return false
	}
	if _, ok := a.byPlatID[platIDKey]; ok {
		return true
	}
	if idLower != "" {
		if _, ok := a.entries[idLower]; ok {
			return true
		}
	}
	return false
}

func (a *Allowlist) reloadIfChanged() {
	if !a.Enabled() {
		return
	}

	info, err := os.Stat(a.path)
	if err != nil {
		a.mu.Lock()
		wasLoaded := a.loaded
		a.loaded = false
		a.entries = make(map[string]struct{})
		a.byPlatID = make(map[string]struct{})
		a.mu.Unlock()
		if wasLoaded || !os.IsNotExist(err) {
			a.logger.Warn("allowlist file unreadable; denying requests until fixed",
				slog.String("path", a.path),
				slog.Any("err", err),
			)
		}
		return
	}

	a.mu.RLock()
	unchanged := a.loaded && info.ModTime().Equal(a.modTime) && info.Size() == a.size
	a.mu.RUnlock()
	if unchanged {
		return
	}

	f, err := os.Open(a.path)
	if err != nil {
		a.logger.Warn("failed to open allowlist file", slog.String("path", a.path), slog.Any("err", err))
		return
	}
	defer f.Close()

	entries := make(map[string]struct{})
	byPlatID := make(map[string]struct{})

	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := scanner.Text()
		if hashIdx := strings.IndexByte(line, '#'); hashIdx >= 0 {
			line = line[:hashIdx]
		}
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}

		// Support PsyNet pipe format: Steam|76561199047811285|0
		if strings.Contains(line, "|") {
			parts := strings.Split(line, "|")
			if len(parts) >= 2 {
				p := strings.ToLower(strings.TrimSpace(parts[0]))
				id := strings.ToLower(strings.TrimSpace(parts[1]))
				if p != "" && id != "" {
					byPlatID[p+":"+id] = struct{}{}
					continue
				}
			}
		}

		// Support explicit prefix: steam:<id>, epic:<id>, ps4:<id>, xboxone:<id>, switch:<id>
		if colonIdx := strings.IndexByte(line, ':'); colonIdx > 0 {
			prefix := strings.ToLower(strings.TrimSpace(line[:colonIdx]))
			val := strings.ToLower(strings.TrimSpace(line[colonIdx+1:]))
			if val != "" {
				switch prefix {
				case "name", "user", "username":
					a.logger.Warn("allowlist entry by username ignored; use platform:id", slog.String("entry", line))
					continue
				case "steam", "epic", "egs", "ps4", "psn", "ps5", "xbox", "xboxone", "xbl", "switch", "nintendo":
					normPlat := normalizeAllowlistPlatform(prefix)
					byPlatID[normPlat+":"+val] = struct{}{}
					continue
				}
			}
		}

		// Lists written for older versions may hold usernames: keep them harmless but say so.
		if strings.Trim(strings.ToLower(line), "0123456789abcdef") != "" {
			a.logger.Warn("allowlist entry looks like a username; only player IDs are checked", slog.String("entry", line))
		}
		entries[strings.ToLower(line)] = struct{}{}
	}
	if err := scanner.Err(); err != nil {
		a.logger.Warn("error scanning allowlist file", slog.String("path", a.path), slog.Any("err", err))
		return
	}

	a.mu.Lock()
	a.entries = entries
	a.byPlatID = byPlatID
	a.modTime = info.ModTime()
	a.size = info.Size()
	a.loaded = true
	total := len(entries) + len(byPlatID)
	a.mu.Unlock()

	a.logger.Info("loaded player allowlist",
		slog.String("path", a.path),
		slog.Int("entries", total),
	)
}

func normalizeAllowlistPlatform(p string) string {
	switch p {
	case "egs":
		return "epic"
	case "psn", "ps5":
		return "ps4"
	case "xbox", "xbl":
		return "xboxone"
	case "nintendo":
		return "switch"
	default:
		return p
	}
}
