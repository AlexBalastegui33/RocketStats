package psynet

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"
)

const (
	AuthModeEGS       = "egs"
	AuthModeEOSDevice = "eos_device"
)

// StoredSession holds refresh credentials persisted to disk with 0600 permissions.
// None of these fields are ever written to logs.
type StoredSession struct {
	AuthMode        string    `json:"auth_mode"`
	EGSRefreshToken string    `json:"egs_refresh_token,omitempty"`
	EOSRefreshToken string    `json:"eos_refresh_token,omitempty"`
	AccountID       string    `json:"account_id,omitempty"`
	DisplayName     string    `json:"display_name,omitempty"`
	UpdatedAt       time.Time `json:"updated_at"`
}

// HasRefreshToken reports whether the stored session can be refreshed without re-login.
func (s StoredSession) HasRefreshToken() bool {
	return s.EGSRefreshToken != "" || s.EOSRefreshToken != ""
}

// SessionStore persists Epic/EOS refresh tokens atomically with 0600 permissions.
type SessionStore struct {
	path string
	mu   sync.Mutex
}

// NewSessionStore creates a store backed by the given file path.
func NewSessionStore(path string) *SessionStore {
	return &SessionStore{path: path}
}

// Path returns the configured file path.
func (s *SessionStore) Path() string {
	return s.path
}

// Load reads the persisted session from disk.
// Returns (nil, os.ErrNotExist) when no session file exists yet.
func (s *SessionStore) Load() (*StoredSession, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	data, err := os.ReadFile(s.path)
	if err != nil {
		return nil, err
	}

	var sess StoredSession
	if err := json.Unmarshal(data, &sess); err != nil {
		return nil, fmt.Errorf("parse session file %q: %w", s.path, err)
	}
	if !sess.HasRefreshToken() {
		return nil, errors.New("session file does not contain any refresh token")
	}
	return &sess, nil
}

// Save writes the session atomically using mode 0600 (owner read/write only).
func (s *SessionStore) Save(sess *StoredSession) error {
	if sess == nil {
		return errors.New("cannot save nil session")
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	sess.UpdatedAt = time.Now().UTC()

	dir := filepath.Dir(s.path)
	if dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			return fmt.Errorf("create session directory %q: %w", dir, err)
		}
	}

	payload, err := json.MarshalIndent(sess, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal session: %w", err)
	}
	payload = append(payload, '\n')

	tmpPath := s.path + ".tmp"
	f, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return fmt.Errorf("open temp session file: %w", err)
	}

	if _, err := f.Write(payload); err != nil {
		_ = f.Close()
		_ = os.Remove(tmpPath)
		return fmt.Errorf("write temp session file: %w", err)
	}
	if err := f.Sync(); err != nil {
		_ = f.Close()
		_ = os.Remove(tmpPath)
		return fmt.Errorf("sync temp session file: %w", err)
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return fmt.Errorf("close temp session file: %w", err)
	}

	// Enforce 0600 explicitly regardless of process umask (effective on Linux/macOS).
	_ = os.Chmod(tmpPath, 0o600)

	if err := os.Rename(tmpPath, s.path); err != nil {
		_ = os.Remove(tmpPath)
		return fmt.Errorf("replace session file: %w", err)
	}
	_ = os.Chmod(s.path, 0o600)
	return nil
}
