package psynet

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

type fakeBuildTarget struct {
	mu           sync.Mutex
	info         BuildInfo
	reconnectErr error
	reconnects   int
}

func (f *fakeBuildTarget) ActiveBuildInfo() BuildInfo {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.info
}

func (f *fakeBuildTarget) ApplyBuildInfo(info BuildInfo) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.info = info
}

func (f *fakeBuildTarget) Reconnect(_ context.Context) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.reconnects++
	return f.reconnectErr
}

func makeFakePsyNetSource(gv, fs, bs string) string {
	return fmt.Sprintf(`package rlapi
const (
	baseURL     = "https://api.rlpp.psynet.gg/rpc"
	gameVersion = %q
	featureSet  = %q
	buildSecret = %q
)
`, gv, fs, bs)
}

func TestParseAndPersistBuildInfoToEnv(t *testing.T) {
	src := makeFakePsyNetSource("261215.33795.537503", "PrimeUpdate61_NEW", "secret123456")
	info, err := ParseBuildInfoFromSource(src)
	if err != nil {
		t.Fatalf("ParseBuildInfoFromSource failed: %v", err)
	}
	if info.GameVersion != "261215.33795.537503" || info.FeatureSet != "PrimeUpdate61_NEW" || info.BuildSecret != "secret123456" {
		t.Fatalf("unexpected parsed info: %+v", info)
	}

	envPath := filepath.Join(t.TempDir(), ".env")
	initial := "# comment\nBRIDGE_API_KEY=keep_me_secret\nRL_GAME_VERSION=\nRL_FEATURE_SET=old\nRL_BUILD_SECRET=\n"
	if err := os.WriteFile(envPath, []byte(initial), 0o600); err != nil {
		t.Fatalf("write initial env: %v", err)
	}

	if err := PersistBuildInfoToEnv(envPath, info); err != nil {
		t.Fatalf("PersistBuildInfoToEnv failed: %v", err)
	}

	raw, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("read env: %v", err)
	}
	text := string(raw)
	for _, expected := range []string{
		"BRIDGE_API_KEY=keep_me_secret",
		"RL_GAME_VERSION=261215.33795.537503",
		"RL_FEATURE_SET=PrimeUpdate61_NEW",
		"RL_BUILD_SECRET=secret123456",
	} {
		if !strings.Contains(text, expected) {
			t.Fatalf("expected %q in .env, got:\n%s", expected, text)
		}
	}
}

func TestVersionAutoUpdaterRetriesUntilRepoHasNewBuild(t *testing.T) {
	oldInfo := BuildInfo{
		GameVersion: "261208.8323.537086",
		FeatureSet:  "PrimeUpdate61_OLD",
		BuildSecret: "oldsecret",
	}
	newInfo := BuildInfo{
		GameVersion: "261215.33795.537503",
		FeatureSet:  "PrimeUpdate61_NEW",
		BuildSecret: "newsecret",
	}

	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := hits.Add(1)
		if n < 2 {
			// First check: dank/rlapi still has the old version -> must retry on ticker.
			_, _ = w.Write([]byte(makeFakePsyNetSource(oldInfo.GameVersion, oldInfo.FeatureSet, oldInfo.BuildSecret)))
			return
		}
		_, _ = w.Write([]byte(makeFakePsyNetSource(newInfo.GameVersion, newInfo.FeatureSet, newInfo.BuildSecret)))
	}))
	defer srv.Close()

	envPath := filepath.Join(t.TempDir(), ".env")
	_ = os.WriteFile(envPath, []byte("BRIDGE_API_KEY=abc\nRL_GAME_VERSION=\n"), 0o600)

	target := &fakeBuildTarget{info: oldInfo}
	updatedCh := make(chan BuildInfo, 1)

	updater := NewVersionAutoUpdater(context.Background(), VersionAutoUpdaterConfig{
		Target:        target,
		EnvFilePath:   envPath,
		SourceURL:     srv.URL,
		RetryInterval: 25 * time.Millisecond,
		OnUpdated: func(info BuildInfo) {
			updatedCh <- info
		},
	})
	defer updater.Close()

	// Duplicate mismatch notifications must only run a single watcher loop.
	updater.NotifyVersionMismatch()
	updater.NotifyVersionMismatch()

	select {
	case got := <-updatedCh:
		if !got.Equal(newInfo) {
			t.Fatalf("expected %+v, got %+v", newInfo, got)
		}
	case <-time.After(2 * time.Second):
		t.Fatalf("timed out waiting for auto-updater to apply new build info (hits=%d)", hits.Load())
	}

	if hits.Load() < 2 {
		t.Fatalf("expected at least 2 GitHub checks (initial + retry), got %d", hits.Load())
	}
	if !target.ActiveBuildInfo().Equal(newInfo) {
		t.Fatalf("target build info not updated: %+v", target.ActiveBuildInfo())
	}

	// Verify persisted to .env
	raw, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("read .env: %v", err)
	}
	if !strings.Contains(string(raw), "RL_GAME_VERSION=261215.33795.537503") ||
		!strings.Contains(string(raw), "RL_BUILD_SECRET=newsecret") {
		t.Fatalf(".env missing updated values:\n%s", string(raw))
	}
}
