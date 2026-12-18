package psynet

import (
	"errors"
	"testing"
)

func TestClassifyError(t *testing.T) {
	tests := []struct {
		name string
		err  error
		want ErrorKind
	}{
		{"session not active", errors.New("SessionNotActive: "), ErrKindConnection},
		{"server disconnect", errors.New("websocket: close 1000 (normal): ServerDisconnect"), ErrKindConnection},
		{"call limit reached", errors.New("CallLimitReached: Too many requests"), ErrKindRateLimit},
		{"version mismatch", errors.New("VersionMismatch: Client outdated"), ErrKindVersionMismatch},
		{"auth failed", errors.New("authentication failed: 400, errors.com.epicgames.account.oauth.token_invalid"), ErrKindAuthFailed},
		{"player not found", errors.New("InvalidParameters: PlayerNotFound"), ErrKindNotFound},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := ClassifyError(tc.err)
			if got.Kind != tc.want {
				t.Fatalf("ClassifyError(%q) = %q, want %q", tc.err, got.Kind, tc.want)
			}
		})
	}
}
