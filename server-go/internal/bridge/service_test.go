package bridge_test

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dank/rlapi"

	"rocketstats-bridge/internal/bridge"
	"rocketstats-bridge/internal/psynet"
)

type mockPsyNetClient struct {
	mu          sync.Mutex
	callTimes   []time.Time
	calledIDs   []string
	inFlight    atomic.Int32
	maxInFlight atomic.Int32
	fn          func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error)
}

func (m *mockPsyNetClient) GetPlayerSkill(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
	cur := m.inFlight.Add(1)
	for {
		prev := m.maxInFlight.Load()
		if cur <= prev || m.maxInFlight.CompareAndSwap(prev, cur) {
			break
		}
	}
	defer m.inFlight.Add(-1)

	m.mu.Lock()
	m.callTimes = append(m.callTimes, time.Now())
	m.calledIDs = append(m.calledIDs, playerID)
	m.mu.Unlock()

	if m.fn != nil {
		return m.fn(ctx, platform, playerID)
	}
	return sampleSkillResult(platform, playerID), nil
}

func (m *mockPsyNetClient) Close() error { return nil }

func (m *mockPsyNetClient) CallsCount() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return len(m.callTimes)
}

func (m *mockPsyNetClient) CallTimes() []time.Time {
	m.mu.Lock()
	defer m.mu.Unlock()
	cp := make([]time.Time, len(m.callTimes))
	copy(cp, m.callTimes)
	return cp
}

func sampleSkillResult(platform rlapi.Platform, playerID string) *psynet.PlayerSkillResult {
	return &psynet.PlayerSkillResult{
		Platform:       string(platform),
		PlayerID:       playerID,
		PsyNetPlayerID: rlapi.NewPlayerID(platform, playerID).String(),
		Playlists: []psynet.PlaylistSkill{
			{
				PlaylistID:      11,
				PlaylistName:    "Ranked Doubles (2v2)",
				SkillRating:     1215,
				RawMMR:          55.75,
				Mu:              55.75,
				Sigma:           2.5,
				Tier:            16,
				TierName:        "Champion I",
				Division:        1,
				DivisionDisplay: 2,
				MatchesPlayed:   42,
			},
		},
		RewardLevels: psynet.RewardLevels{SeasonLevel: 16, SeasonLevelWins: 10},
	}
}

func discardLogger() *slog.Logger {
	return slog.New(slog.NewTextHandler(io.Discard, nil))
}

func TestService_ThreeConcurrentRequestsAreStrictlySequential(t *testing.T) {
	const minInterval = 2 * time.Second

	mock := &mockPsyNetClient{
		fn: func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
			time.Sleep(15 * time.Millisecond)
			return sampleSkillResult(platform, playerID), nil
		},
	}

	svc := bridge.NewService(mock, bridge.ServiceConfig{
		MinRequestInterval:   minInterval,
		CacheTTL:             25 * time.Second,
		MaxQueueSize:         10,
		PsyNetRequestTimeout: 5 * time.Second,
		Logger:               discardLogger(),
	})
	defer svc.Close()

	players := []string{"friend-1", "friend-2", "friend-3"}
	var wg sync.WaitGroup
	errCh := make(chan error, len(players))

	for _, id := range players {
		wg.Add(1)
		go func(playerID string) {
			defer wg.Done()
			ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
			defer cancel()
			resp, err := svc.LookupPlayer(ctx, rlapi.PlatformEpic, playerID)
			if err != nil {
				errCh <- err
				return
			}
			if resp.Cached {
				errCh <- errors.New("expected fresh non-cached response on first lookup")
			}
		}(id)
	}

	wg.Wait()
	close(errCh)
	for err := range errCh {
		t.Fatalf("unexpected lookup error: %v", err)
	}

	if got := mock.maxInFlight.Load(); got != 1 {
		t.Fatalf("expected strictly sequential calls (max in-flight = 1), got %d", got)
	}

	times := mock.CallTimes()
	if len(times) != 3 {
		t.Fatalf("expected 3 upstream calls, got %d", len(times))
	}

	// Allow a small 30ms tolerance for OS timer jitter while proving ~2s strict spacing.
	minAllowed := minInterval - 30*time.Millisecond
	gap1 := times[1].Sub(times[0])
	gap2 := times[2].Sub(times[1])

	if gap1 < minAllowed {
		t.Fatalf("gap between call 1 and call 2 too short: got %v, want >= %v", gap1, minAllowed)
	}
	if gap2 < minAllowed {
		t.Fatalf("gap between call 2 and call 3 too short: got %v, want >= %v", gap2, minAllowed)
	}
}

func TestService_CachePreventsDuplicateCallsWithinTTL(t *testing.T) {
	mock := &mockPsyNetClient{}
	svc := bridge.NewService(mock, bridge.ServiceConfig{
		MinRequestInterval:   500 * time.Millisecond,
		CacheTTL:             300 * time.Millisecond,
		MaxQueueSize:         10,
		PsyNetRequestTimeout: 2 * time.Second,
		Logger:               discardLogger(),
	})
	defer svc.Close()

	ctx := context.Background()

	first, err := svc.LookupPlayer(ctx, rlapi.PlatformEpic, "player-abc")
	if err != nil {
		t.Fatalf("first lookup failed: %v", err)
	}
	if first.Cached {
		t.Fatal("first lookup should not be cached")
	}

	// Second call within TTL must hit cache immediately without touching mock or waiting minInterval.
	start := time.Now()
	second, err := svc.LookupPlayer(ctx, rlapi.PlatformEpic, "player-abc")
	elapsed := time.Since(start)
	if err != nil {
		t.Fatalf("second lookup failed: %v", err)
	}
	if !second.Cached {
		t.Fatal("second lookup within TTL should return cached=true")
	}
	if elapsed > 100*time.Millisecond {
		t.Fatalf("cached lookup should return immediately, took %v", elapsed)
	}
	if mock.CallsCount() != 1 {
		t.Fatalf("expected mock to be called only once within TTL, got %d", mock.CallsCount())
	}

	// Wait until TTL expires, then confirm a fresh call reaches mock.
	time.Sleep(350 * time.Millisecond)
	third, err := svc.LookupPlayer(ctx, rlapi.PlatformEpic, "player-abc")
	if err != nil {
		t.Fatalf("third lookup after TTL failed: %v", err)
	}
	if third.Cached {
		t.Fatal("lookup after TTL expiry should return cached=false")
	}
	if mock.CallsCount() != 2 {
		t.Fatalf("expected mock to be called twice after TTL expiry, got %d", mock.CallsCount())
	}
}

func TestService_CircuitBreakerHaltsCallsOnRateLimit(t *testing.T) {
	mock := &mockPsyNetClient{
		fn: func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
			return nil, errors.New("CallLimitReached: Too many requests to Skills/GetPlayerSkill")
		},
	}

	svc := bridge.NewService(mock, bridge.ServiceConfig{
		MinRequestInterval:   100 * time.Millisecond,
		CacheTTL:             25 * time.Second,
		MaxQueueSize:         10,
		PsyNetRequestTimeout: 2 * time.Second,
		RateLimitCooldown:    2 * time.Minute,
		Logger:               discardLogger(),
	})
	defer svc.Close()

	ctx := context.Background()

	// First call trips the circuit breaker.
	_, err := svc.LookupPlayer(ctx, rlapi.PlatformEpic, "player-1")
	var cooldownErr *bridge.CooldownError
	if !errors.As(err, &cooldownErr) {
		t.Fatalf("expected CooldownError on rate limit, got %v", err)
	}
	if cooldownErr.Reason != psynet.ErrKindRateLimit {
		t.Fatalf("expected reason %q, got %q", psynet.ErrKindRateLimit, cooldownErr.Reason)
	}
	if cooldownErr.RetryAfter < time.Minute {
		t.Fatalf("expected cooldown >= 1m, got %v", cooldownErr.RetryAfter)
	}

	// Second call must be blocked immediately without calling PsyNet again.
	_, err = svc.LookupPlayer(ctx, rlapi.PlatformEpic, "player-2")
	if !errors.As(err, &cooldownErr) {
		t.Fatalf("expected CooldownError while circuit breaker is open, got %v", err)
	}
	if mock.CallsCount() != 1 {
		t.Fatalf("expected circuit breaker to prevent further mock calls; got %d calls", mock.CallsCount())
	}

	health := svc.Health()
	if !health.InCooldown || health.CooldownReason != string(psynet.ErrKindRateLimit) || health.RetryAfterSeconds <= 0 {
		t.Fatalf("unexpected health snapshot during cooldown: %+v", health)
	}
}

func TestService_CircuitBreakerHaltsCallsOnVersionMismatch(t *testing.T) {
	mock := &mockPsyNetClient{
		fn: func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
			return nil, errors.New("VersionMismatch: Client version outdated")
		},
	}

	svc := bridge.NewService(mock, bridge.ServiceConfig{
		MinRequestInterval: 100 * time.Millisecond,
		CacheTTL:           25 * time.Second,
		MaxQueueSize:       10,
		AuthErrorCooldown:  5 * time.Minute,
		Logger:             discardLogger(),
	})
	defer svc.Close()

	_, err := svc.LookupPlayer(context.Background(), rlapi.PlatformEpic, "player-1")
	var cooldownErr *bridge.CooldownError
	if !errors.As(err, &cooldownErr) || cooldownErr.Reason != psynet.ErrKindVersionMismatch {
		t.Fatalf("expected version_mismatch CooldownError, got %v", err)
	}

	_, err = svc.LookupPlayer(context.Background(), rlapi.PlatformEpic, "player-2")
	if !errors.As(err, &cooldownErr) {
		t.Fatalf("expected blocked call during version mismatch cooldown, got %v", err)
	}
	if mock.CallsCount() != 1 {
		t.Fatalf("expected 1 mock call total, got %d", mock.CallsCount())
	}
}

func TestService_QueueFullAndContextCancellation(t *testing.T) {
	blockCh := make(chan struct{})
	startedCh := make(chan struct{}, 1)

	mock := &mockPsyNetClient{
		fn: func(ctx context.Context, platform rlapi.Platform, playerID string) (*psynet.PlayerSkillResult, error) {
			select {
			case startedCh <- struct{}{}:
			default:
			}
			<-blockCh
			return sampleSkillResult(platform, playerID), nil
		},
	}

	svc := bridge.NewService(mock, bridge.ServiceConfig{
		MinRequestInterval:   100 * time.Millisecond,
		CacheTTL:             25 * time.Second,
		MaxQueueSize:         1,
		PsyNetRequestTimeout: 5 * time.Second,
		Logger:               discardLogger(),
	})
	defer svc.Close()

	// Job 1 occupies the worker.
	done1 := make(chan error, 1)
	go func() {
		_, err := svc.LookupPlayer(context.Background(), rlapi.PlatformEpic, "p1")
		done1 <- err
	}()
	<-startedCh

	// Job 2 occupies the single slot in the bounded queue, and will be cancelled before execution.
	ctx2, cancel2 := context.WithCancel(context.Background())
	done2 := make(chan error, 1)
	go func() {
		_, err := svc.LookupPlayer(ctx2, rlapi.PlatformEpic, "p2")
		done2 <- err
	}()
	// Give Job 2 a moment to enter the queue.
	time.Sleep(40 * time.Millisecond)

	// Job 3 should fail immediately with ErrQueueFull.
	_, err3 := svc.LookupPlayer(context.Background(), rlapi.PlatformEpic, "p3")
	if !errors.Is(err3, bridge.ErrQueueFull) {
		t.Fatalf("expected ErrQueueFull when queue is full, got %v", err3)
	}

	// Cancel Job 2 before Job 1 finishes; worker must skip Job 2 without calling mock.
	cancel2()
	if err := <-done2; !errors.Is(err, context.Canceled) {
		t.Fatalf("expected context.Canceled for cancelled queued job, got %v", err)
	}

	close(blockCh)
	if err := <-done1; err != nil {
		t.Fatalf("job 1 failed: %v", err)
	}

	// Give worker a moment to dequeue and skip cancelled Job 2.
	time.Sleep(50 * time.Millisecond)
	if mock.CallsCount() != 1 {
		t.Fatalf("expected cancelled job to be skipped (1 total mock call), got %d", mock.CallsCount())
	}
}
