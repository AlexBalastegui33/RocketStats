package httpapi_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/dank/rlapi"

	"rocketstats-bridge/internal/bridge"
	"rocketstats-bridge/internal/httpapi"
	"rocketstats-bridge/internal/psynet"
)

type stubClient struct {
	calls int
	fn    func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error)
}

func (s *stubClient) GetPlayerSkill(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
	s.calls++
	if s.fn != nil {
		return s.fn(ctx, platform, playerID)
	}
	return &psynet.PlayerSkillResult{
		Platform:       string(platform),
		PlayerID:       playerID,
		PsyNetPlayerID: rlapi.NewPlayerID(platform, playerID).String(),
		Playlists: []psynet.PlaylistSkill{
			{
				PlaylistID:      11,
				PlaylistName:    "Ranked Doubles (2v2)",
				SkillRating:     1150,
				RawMMR:          52.5,
				Tier:            15,
				TierName:        "Diamond III",
				Division:        2,
				DivisionDisplay: 3,
				MatchesPlayed:   20,
			},
		},
	}, nil
}

func (s *stubClient) Close() error { return nil }

func TestGetMMR_RequiresValidBridgeAPIKeyAndNeverLogsSecrets(t *testing.T) {
	const secretKey = "super-secret-bridge-key-1234567890"
	const wrongKey = "wrong-attacker-token-987654321"

	var logBuf bytes.Buffer
	logger := slog.New(slog.NewTextHandler(&logBuf, &slog.HandlerOptions{Level: slog.LevelDebug}))

	stub := &stubClient{}
	svc := bridge.NewService(stub, bridge.ServiceConfig{
		MinRequestInterval: 100 * time.Millisecond,
		CacheTTL:           25 * time.Second,
		MaxQueueSize:       10,
		Logger:             logger,
	})
	defer svc.Close()

	srv := httpapi.NewServer(svc, httpapi.NewAuthenticator(secretKey, "", 0, logger), logger)

	// 1. Missing API key -> 401
	req := httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=abc123", nil)
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 without key, got %d", rec.Code)
	}

	// 2. Wrong Bearer token -> 401
	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=abc123", nil)
	req.Header.Set("Authorization", "Bearer "+wrongKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 with wrong Bearer token, got %d", rec.Code)
	}

	// 3. Wrong X-API-Key -> 401
	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=abc123", nil)
	req.Header.Set("X-API-Key", wrongKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 with wrong X-API-Key, got %d", rec.Code)
	}

	// 4. Valid Authorization: Bearer -> 200 OK (cached: false)
	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=abc123", nil)
	req.Header.Set("Authorization", "Bearer "+secretKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 with valid Bearer token, got %d: %s", rec.Code, rec.Body.String())
	}

	var payload struct {
		Platform     string                 `json:"platform"`
		PlayerID     string                 `json:"player_id"`
		Cached       bool                   `json:"cached"`
		TimestampUTC string                 `json:"timestamp_utc"`
		Playlists    []psynet.PlaylistSkill `json:"playlists"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("invalid JSON response: %v", err)
	}
	if payload.Platform != "Epic" || payload.PlayerID != "abc123" || payload.Cached {
		t.Fatalf("unexpected payload: %+v", payload)
	}
	if len(payload.Playlists) != 1 || payload.Playlists[0].SkillRating != 1150 {
		t.Fatalf("unexpected playlists: %+v", payload.Playlists)
	}

	// 5. Valid X-API-Key -> 200 OK (cached: true)
	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=abc123", nil)
	req.Header.Set("X-API-Key", secretKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 with valid X-API-Key, got %d", rec.Code)
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("invalid JSON response: %v", err)
	}
	if !payload.Cached {
		t.Fatal("expected second request to be served from cache")
	}

	// 6. Logs must NEVER contain either the expected API key or attacker token.
	logs := logBuf.String()
	if strings.Contains(logs, secretKey) {
		t.Fatal("SECURITY VIOLATION: BRIDGE_API_KEY was written to logs")
	}
	if strings.Contains(logs, wrongKey) {
		t.Fatal("SECURITY VIOLATION: provided auth token was written to logs")
	}
}

func TestGetMMR_RateLimitReturns429AndRetryAfterHeader(t *testing.T) {
	const secretKey = "super-secret-bridge-key-1234567890"

	stub := &stubClient{
		fn: func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
			return nil, errors.New("CallLimitReached: slow down")
		},
	}
	svc := bridge.NewService(stub, bridge.ServiceConfig{
		MinRequestInterval: 100 * time.Millisecond,
		CacheTTL:           25 * time.Second,
		MaxQueueSize:       10,
		RateLimitCooldown:  180 * time.Second,
	})
	defer svc.Close()

	srv := httpapi.NewServer(svc, httpapi.NewAuthenticator(secretKey, "", 0, nil), nil)

	req := httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=steam&id=76561197960287930", nil)
	req.Header.Set("Authorization", "Bearer "+secretKey)
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)

	if rec.Code != http.StatusTooManyRequests {
		t.Fatalf("expected 429 on rate limit, got %d: %s", rec.Code, rec.Body.String())
	}

	retryAfter := rec.Header().Get("Retry-After")
	secs, err := strconv.Atoi(retryAfter)
	if err != nil || secs <= 0 {
		t.Fatalf("expected positive integer Retry-After header, got %q", retryAfter)
	}

	// /health must report in_cooldown=true without exposing the API key.
	hReq := httptest.NewRequest(http.MethodGet, "/health", nil)
	hRec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(hRec, hReq)
	if hRec.Code != http.StatusOK {
		t.Fatalf("expected 200 on /health, got %d", hRec.Code)
	}
	body := hRec.Body.String()
	if strings.Contains(body, secretKey) {
		t.Fatal("SECURITY VIOLATION: /health exposed API key")
	}
	if !strings.Contains(body, `"in_cooldown":true`) {
		t.Fatalf("expected in_cooldown=true in /health, got: %s", body)
	}
}

func TestGetMMR_AllowlistFiltersByPlayerIDAndHotReloads(t *testing.T) {
	const secretKey = "super-secret-bridge-key-1234567890"

	dir := t.TempDir()
	allowPath := dir + "/allowed_players.txt"
	initial := strings.Join([]string{
		"# Amigos permitidos",
		"name:AlexBalastegui  # los nombres se ignoran",
		"steam:76561199047811285",
		"epic:82bb4d471e9a4c5d850da0dad8fb7006",
	}, "\n") + "\n"
	if err := os.WriteFile(allowPath, []byte(initial), 0o600); err != nil {
		t.Fatalf("write allowlist: %v", err)
	}

	stub := &stubClient{}
	svc := bridge.NewService(stub, bridge.ServiceConfig{
		MinRequestInterval: 20 * time.Millisecond,
		CacheTTL:           25 * time.Second,
		MaxQueueSize:       10,
	})
	defer svc.Close()

	al := httpapi.NewAllowlist(allowPath, nil)
	srv := httpapi.NewServer(svc, httpapi.NewAuthenticator(secretKey, "", 0, nil), nil, al)

	// 1. Unknown user -> 403 Forbidden (must NOT hit PsyNet mock!)
	req := httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=steam&id=999999999&username=RandomGuy", nil)
	req.Header.Set("Authorization", "Bearer "+secretKey)
	rec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for non-allowlisted user, got %d: %s", rec.Code, rec.Body.String())
	}
	if stub.calls != 0 {
		t.Fatalf("expected 0 PsyNet calls for rejected user, got %d", stub.calls)
	}

	// 2. Allowed by Steam ID even without username -> 200 OK
	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=steam&id=76561199047811285", nil)
	req.Header.Set("Authorization", "Bearer "+secretKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 for allowlisted steam id, got %d: %s", rec.Code, rec.Body.String())
	}

	// 3. An allowed username sent by the client must NOT grant access to another ID -> 403
	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=111111&username=alexbalastegui", nil)
	req.Header.Set("Authorization", "Bearer "+secretKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for a spoofed username, got %d: %s", rec.Code, rec.Body.String())
	}

	// 4. Hot-reload: add a new friend to file (change size & modtime) -> 200 OK without restart!
	updated := initial + "123456789\n"
	if err := os.WriteFile(allowPath, []byte(updated), 0o600); err != nil {
		t.Fatalf("update allowlist: %v", err)
	}
	future := time.Now().Add(2 * time.Second)
	_ = os.Chtimes(allowPath, future, future)

	req = httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=steam&id=123456789", nil)
	req.Header.Set("Authorization", "Bearer "+secretKey)
	rec = httptest.NewRecorder()
	srv.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 after hot-reload adding a new ID, got %d: %s", rec.Code, rec.Body.String())
	}

	// 5. /health reports allowlist_enabled=true and allowlist_entries=3 without leaking names.
	hReq := httptest.NewRequest(http.MethodGet, "/health", nil)
	hRec := httptest.NewRecorder()
	srv.Handler().ServeHTTP(hRec, hReq)
	hBody := hRec.Body.String()
	if !strings.Contains(hBody, `"allowlist_enabled":true`) || !strings.Contains(hBody, `"allowlist_entries":3`) {
		t.Fatalf("unexpected /health allowlist fields: %s", hBody)
	}
	if strings.Contains(hBody, "AlexBalastegui") {
		t.Fatalf("/health leaked allowlist usernames: %s", hBody)
	}
}

func TestGetMMR_ClientKeysCanBeRevokedAndAreRateLimited(t *testing.T) {
	const anaKey = "ana-key-0123456789-0123456789-0123456789"
	const luisKey = "luis-key-0123456789-0123456789-0123456789"

	path := t.TempDir() + "/client_keys.txt"
	if err := os.WriteFile(path, []byte("# amigos\nana = "+anaKey+"\nluis = "+luisKey+"\ncorta = abc\n"), 0o600); err != nil {
		t.Fatalf("write keys: %v", err)
	}

	var logBuf bytes.Buffer
	logger := slog.New(slog.NewTextHandler(&logBuf, nil))
	svc := bridge.NewService(&stubClient{}, bridge.ServiceConfig{
		MinRequestInterval: 20 * time.Millisecond,
		CacheTTL:           25 * time.Second,
		MaxQueueSize:       10,
	})
	defer svc.Close()
	srv := httpapi.NewServer(svc, httpapi.NewAuthenticator("", path, 2, logger), logger)

	get := func(key string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodGet, "/v1/mmr?platform=epic&id=abc123", nil)
		req.Header.Set("Authorization", "Bearer "+key)
		rec := httptest.NewRecorder()
		srv.Handler().ServeHTTP(rec, req)
		return rec
	}

	// Short keys and an empty key (no shared key configured) never authenticate.
	for _, key := range []string{"abc", ""} {
		if rec := get(key); rec.Code != http.StatusUnauthorized {
			t.Fatalf("expected 401 for key %q, got %d", key, rec.Code)
		}
	}

	// Ana spends her 2 requests per minute; Luis keeps his own budget.
	for i := 0; i < 2; i++ {
		if rec := get(anaKey); rec.Code != http.StatusOK {
			t.Fatalf("expected 200 for ana, got %d: %s", rec.Code, rec.Body.String())
		}
	}
	rec := get(anaKey)
	if rec.Code != http.StatusTooManyRequests {
		t.Fatalf("expected 429 over the limit, got %d", rec.Code)
	}
	if secs, err := strconv.Atoi(rec.Header().Get("Retry-After")); err != nil || secs < 1 {
		t.Fatalf("expected positive Retry-After, got %q", rec.Header().Get("Retry-After"))
	}
	if rec := get(luisKey); rec.Code != http.StatusOK {
		t.Fatalf("expected 200 for luis, got %d", rec.Code)
	}

	// Removing Luis' line revokes only his key, without restarting.
	if err := os.WriteFile(path, []byte("ana = "+anaKey+"\n"), 0o600); err != nil {
		t.Fatalf("update keys: %v", err)
	}
	if rec := get(luisKey); rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 for a revoked key, got %d", rec.Code)
	}
	if rec := get(anaKey); rec.Code == http.StatusUnauthorized {
		t.Fatal("ana's key must keep working after revoking luis")
	}

	if logs := logBuf.String(); strings.Contains(logs, anaKey) || strings.Contains(logs, luisKey) {
		t.Fatal("SECURITY VIOLATION: a client key was written to logs")
	}
}
