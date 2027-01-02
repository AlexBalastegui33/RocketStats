package httpapi

import (
	"bufio"
	"log/slog"
	"math"
	"os"
	"strings"
	"sync"
	"time"
)

const (
	// sharedClientName identifies requests signed with the legacy shared BRIDGE_API_KEY.
	sharedClientName = "shared"
	// minClientKeyLength rejects short, guessable keys in CLIENT_KEYS_FILE.
	minClientKeyLength = 32
)

// Authenticator resolves an API key to the client that owns it and limits how
// many requests each client can make per minute.
//
// Keys come from the optional shared BRIDGE_API_KEY and from CLIENT_KEYS_FILE, a
// hot-reloaded file with one "name = key" per line. Deleting a line revokes that
// person's access without affecting anybody else.
type Authenticator struct {
	sharedKey string
	path      string
	perMinute int
	logger    *slog.Logger
	now       func() time.Time

	mu      sync.Mutex
	loaded  bool
	modTime time.Time
	size    int64
	clients map[string]string // name -> key
	buckets map[string]*bucket
}

type bucket struct {
	tokens float64
	last   time.Time
}

// NewAuthenticator builds an Authenticator. An empty path disables per-client keys,
// an empty sharedKey disables the shared key, and perMinute <= 0 disables the limit.
func NewAuthenticator(sharedKey, path string, perMinute int, logger *slog.Logger) *Authenticator {
	if logger == nil {
		logger = slog.Default()
	}
	a := &Authenticator{
		sharedKey: strings.TrimSpace(sharedKey),
		path:      strings.TrimSpace(path),
		perMinute: perMinute,
		logger:    logger,
		now:       time.Now,
		buckets:   make(map[string]*bucket),
	}
	a.mu.Lock()
	a.reloadIfChanged()
	a.mu.Unlock()
	return a
}

// Authenticate returns the name of the client that owns the key.
// Every key is compared so that timing does not reveal which one matched.
func (a *Authenticator) Authenticate(provided string) (string, bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.reloadIfChanged()

	name, ok := "", false
	if constantTimeEquals(provided, a.sharedKey) {
		name, ok = sharedClientName, true
	}
	for clientName, key := range a.clients {
		if constantTimeEquals(provided, key) {
			name, ok = clientName, true
		}
	}
	return name, ok
}

// Take consumes one request from the client's budget. When the budget is spent it
// returns false and how long to wait for the next one.
func (a *Authenticator) Take(client string) (time.Duration, bool) {
	if a.perMinute <= 0 {
		return 0, true
	}
	a.mu.Lock()
	defer a.mu.Unlock()

	now := a.now()
	limit := float64(a.perMinute)
	perSecond := limit / 60

	b, exists := a.buckets[client]
	if !exists {
		b = &bucket{tokens: limit, last: now}
		a.buckets[client] = b
	}
	b.tokens = math.Min(limit, b.tokens+now.Sub(b.last).Seconds()*perSecond)
	b.last = now
	if b.tokens < 1 {
		return time.Duration((1 - b.tokens) / perSecond * float64(time.Second)), false
	}
	b.tokens--
	return 0, true
}

// reloadIfChanged re-reads the key file when it changes. Callers must hold a.mu.
// A missing or unreadable file revokes every per-client key (fail closed).
func (a *Authenticator) reloadIfChanged() {
	if a.path == "" {
		return
	}
	info, err := os.Stat(a.path)
	if err != nil {
		a.revokeAll(err)
		return
	}
	if a.loaded && info.ModTime().Equal(a.modTime) && info.Size() == a.size {
		return
	}

	f, err := os.Open(a.path)
	if err != nil {
		a.revokeAll(err)
		return
	}
	defer f.Close()

	clients := make(map[string]string)
	scanner := bufio.NewScanner(f)
	for lineNo := 1; scanner.Scan(); lineNo++ {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		name, key, found := strings.Cut(line, "=")
		name, key = strings.TrimSpace(name), strings.TrimSpace(key)
		_, duplicated := clients[name]
		// Log the line number only: the content may be a secret.
		if !found || name == "" || name == sharedClientName || duplicated || len(key) < minClientKeyLength {
			a.logger.Warn("ignoring invalid client key line", slog.Int("line", lineNo))
			continue
		}
		clients[name] = key
	}
	if err := scanner.Err(); err != nil {
		a.revokeAll(err)
		return
	}

	a.clients = clients
	a.modTime = info.ModTime()
	a.size = info.Size()
	a.loaded = true
	a.logger.Info("loaded client keys", slog.Int("clients", len(clients)))
}

func (a *Authenticator) revokeAll(err error) {
	if a.loaded || a.clients == nil {
		a.logger.Warn("client keys file unreadable; per-client keys are disabled until fixed",
			slog.String("path", a.path), slog.Any("err", err))
	}
	a.loaded = false
	a.clients = map[string]string{}
}
