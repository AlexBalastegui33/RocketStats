package bridge

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"math"
	"strings"
	"sync"
	"time"

	"github.com/dank/rlapi"

	"rocketstats-bridge/internal/psynet"
)

var (
	// ErrQueueFull indicates the bounded worker queue has reached MAX_QUEUE_SIZE.
	ErrQueueFull = errors.New("psynet request queue is full")
	// ErrServiceShuttingDown indicates the bridge is shutting down and cannot accept new work.
	ErrServiceShuttingDown = errors.New("bridge service is shutting down")
)

// CooldownError is returned when the circuit breaker is open.
type CooldownError struct {
	Reason     psynet.ErrorKind
	RetryAfter time.Duration
	Cause      error
}

func (e *CooldownError) Error() string {
	secs := RetryAfterSeconds(e.RetryAfter)
	return fmt.Sprintf("psynet paused due to %s (retry after %ds)", e.Reason, secs)
}

func (e *CooldownError) Unwrap() error {
	return e.Cause
}

// RetryAfterSeconds rounds a duration up to whole seconds (minimum 1).
func RetryAfterSeconds(d time.Duration) int {
	secs := int(math.Ceil(d.Seconds()))
	if secs < 1 {
		return 1
	}
	return secs
}

// ServiceConfig configures the sequential queue, cache, and circuit breaker.
type ServiceConfig struct {
	MinRequestInterval   time.Duration
	CacheTTL             time.Duration
	MaxQueueSize         int
	PsyNetRequestTimeout time.Duration
	RateLimitCooldown    time.Duration
	AuthErrorCooldown    time.Duration
	OnVersionMismatch    func()
	Logger               *slog.Logger
}

// LookupResponse wraps the player skill data along with cache and timestamp metadata.
type LookupResponse struct {
	Data      *psynet.PlayerSkillResult
	Cached    bool
	FetchedAt time.Time
}

// HealthSnapshot exposes safe runtime state for GET /health.
type HealthSnapshot struct {
	Status            string
	InCooldown        bool
	CooldownReason    string
	RetryAfterSeconds int
	CooldownUntilUTC  string
	QueueDepth        int
	QueueCapacity     int
	UptimeSeconds     int64
}

type jobResult struct {
	resp *LookupResponse
	err  error
}

type skillJob struct {
	ctx        context.Context
	platform   rlapi.Platform
	playerID   string
	cacheKey   string
	enqueuedAt time.Time
	respCh     chan jobResult
}

// Service serializes all upstream PsyNet requests through a single background worker,
// enforces strict spacing between real calls, caches recent responses, and trips a
// circuit breaker on rate-limit, auth, or version failures.
type Service struct {
	client            psynet.PsyNetClient
	cache             *SkillCache
	breaker           *CircuitBreaker
	minInterval       time.Duration
	reqTimeout        time.Duration
	onVersionMismatch func()
	logger            *slog.Logger
	startedAt   time.Time

	queue     chan *skillJob
	workerCtx context.Context
	cancel    context.CancelFunc
	wg        sync.WaitGroup
	closeOnce sync.Once

	// Owned exclusively by the single worker goroutine (no lock required):
	lastCallStart time.Time
	lastCallEnd   time.Time
}

// NewService starts the single background worker and returns a ready Service.
func NewService(client psynet.PsyNetClient, cfg ServiceConfig) *Service {
	if cfg.MaxQueueSize <= 0 {
		cfg.MaxQueueSize = 50
	}
	if cfg.MinRequestInterval <= 0 {
		cfg.MinRequestInterval = 2 * time.Second
	}
	if cfg.CacheTTL <= 0 {
		cfg.CacheTTL = 25 * time.Second
	}
	if cfg.PsyNetRequestTimeout <= 0 {
		cfg.PsyNetRequestTimeout = 10 * time.Second
	}
	if cfg.RateLimitCooldown <= 0 {
		cfg.RateLimitCooldown = 5 * time.Minute
	}
	if cfg.AuthErrorCooldown <= 0 {
		cfg.AuthErrorCooldown = 10 * time.Minute
	}
	logger := cfg.Logger
	if logger == nil {
		logger = slog.Default()
	}

	workerCtx, cancel := context.WithCancel(context.Background())
	s := &Service{
		client:      client,
		cache:       NewSkillCache(cfg.CacheTTL, nil),
		breaker:     NewCircuitBreaker(cfg.RateLimitCooldown, cfg.AuthErrorCooldown, nil),
		minInterval:       cfg.MinRequestInterval,
		reqTimeout:        cfg.PsyNetRequestTimeout,
		onVersionMismatch: cfg.OnVersionMismatch,
		logger:            logger,
		startedAt:   time.Now().UTC(),
		queue:       make(chan *skillJob, cfg.MaxQueueSize),
		workerCtx:   workerCtx,
		cancel:      cancel,
	}

	s.wg.Add(1)
	go s.runWorker()
	return s
}

// LookupPlayer returns MMR data from cache immediately when fresh, or queues a
// sequential PsyNet lookup respecting r.Context() and the circuit breaker.
func (s *Service) LookupPlayer(ctx context.Context, platform rlapi.Platform, playerID string) (*LookupResponse, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}

	cleanID := strings.TrimSpace(playerID)
	key := makeCacheKey(platform, cleanID)

	// 1. Fast path: return cached entry without touching the queue or PsyNet.
	if cached, fetchedAt, ok := s.cache.Get(key); ok {
		s.logger.Info("cache hit",
			slog.String("platform", string(platform)),
			slog.String("player_id", cleanID),
			slog.Int64("cache_age_ms", time.Since(fetchedAt).Milliseconds()),
		)
		return &LookupResponse{
			Data:      cached,
			Cached:    true,
			FetchedAt: fetchedAt,
		}, nil
	}

	// 2. Circuit breaker check before enqueuing.
	if allowed, retryAfter, reason := s.breaker.Allow(); !allowed {
		s.logger.Warn("request blocked by circuit breaker",
			slog.String("platform", string(platform)),
			slog.String("player_id", cleanID),
			slog.String("reason", string(reason)),
			slog.Int("retry_after_seconds", RetryAfterSeconds(retryAfter)),
		)
		return nil, &CooldownError{Reason: reason, RetryAfter: retryAfter}
	}

	// 3. Reject immediately if service is shutting down.
	select {
	case <-s.workerCtx.Done():
		return nil, ErrServiceShuttingDown
	default:
	}

	job := &skillJob{
		ctx:        ctx,
		platform:   platform,
		playerID:   cleanID,
		cacheKey:   key,
		enqueuedAt: time.Now(),
		respCh:     make(chan jobResult, 1),
	}

	// 4. Enqueue without blocking; fail fast with ErrQueueFull if bounded queue is full.
	select {
	case s.queue <- job:
	default:
		s.logger.Warn("request rejected because queue is full",
			slog.String("platform", string(platform)),
			slog.String("player_id", cleanID),
			slog.Int("queue_capacity", cap(s.queue)),
		)
		return nil, ErrQueueFull
	}

	// 5. Wait for the single worker's result or client cancellation.
	select {
	case res := <-job.respCh:
		return res.resp, res.err
	case <-ctx.Done():
		s.logger.Info("client cancelled while waiting in queue",
			slog.String("platform", string(platform)),
			slog.String("player_id", cleanID),
			slog.Int64("waited_ms", time.Since(job.enqueuedAt).Milliseconds()),
		)
		return nil, ctx.Err()
	}
}

// Health returns a safe status snapshot for GET /health.
func (s *Service) Health() HealthSnapshot {
	b := s.breaker.Status()
	return HealthSnapshot{
		Status:            "ok",
		InCooldown:        b.InCooldown,
		CooldownReason:    string(b.Reason),
		RetryAfterSeconds: b.RetryAfterSeconds,
		CooldownUntilUTC:  b.CooldownUntilUTC,
		QueueDepth:        len(s.queue),
		QueueCapacity:     cap(s.queue),
		UptimeSeconds:     int64(time.Since(s.startedAt).Seconds()),
	}
}

// SetOnVersionMismatch registers a callback invoked whenever PsyNet rejects the game version.
func (s *Service) SetOnVersionMismatch(fn func()) {
	s.onVersionMismatch = fn
}

// ClearCooldown resets the circuit breaker (for example after auto-updating Rocket League build constants).
func (s *Service) ClearCooldown() {
	s.breaker.RecordSuccess()
	s.logger.Info("circuit breaker cooldown cleared")
}

// RecordStartupFailure opens the circuit breaker when initial PsyNet authentication
// fails due to rate limits, invalid credentials, or a game patch, preventing aggressive retries.
func (s *Service) RecordStartupFailure(err error) {
	if err == nil {
		return
	}
	classified := psynet.ClassifyError(err)
	switch classified.Kind {
	case psynet.ErrKindRateLimit:
		cooldown := s.breaker.TripRateLimit(classified.RetryAfter)
		s.logger.Error("startup psynet rate limit reached; circuit breaker activated",
			slog.Int("cooldown_seconds", RetryAfterSeconds(cooldown)),
			slog.Any("cause", err),
		)
	case psynet.ErrKindVersionMismatch:
		cooldown := s.breaker.TripAuthOrVersion(classified.Kind)
		s.logger.Error("STARTUP FAILED - PSYNET VERSION/BUILD REJECTED: Rocket League likely released a patch; pausing retries",
			slog.Int("cooldown_seconds", RetryAfterSeconds(cooldown)),
			slog.String("action_required", "Auto-checking dank/rlapi on GitHub (or set RL_GAME_VERSION, RL_FEATURE_SET, RL_BUILD_SECRET in .env)"),
			slog.Any("cause", err),
		)
		if s.onVersionMismatch != nil {
			s.onVersionMismatch()
		}
	case psynet.ErrKindAuthFailed:
		cooldown := s.breaker.TripAuthOrVersion(classified.Kind)
		s.logger.Error("STARTUP FAILED - EPIC/PSYNET AUTHENTICATION FAILED: pausing retries",
			slog.Int("cooldown_seconds", RetryAfterSeconds(cooldown)),
			slog.String("action_required", "Regenerate the Epic session with -auth-device or -auth-code"),
			slog.Any("cause", err),
		)
	default:
		s.logger.Warn("initial psynet connection failed; will connect lazily on first request",
			slog.String("error_kind", string(classified.Kind)),
			slog.Any("cause", err),
		)
	}
}

// Close stops the background worker, drains pending jobs cleanly, and closes the PsyNet client.
func (s *Service) Close() error {
	var closeErr error
	s.closeOnce.Do(func() {
		s.cancel()
		s.wg.Wait()
		if s.client != nil {
			closeErr = s.client.Close()
		}
	})
	return closeErr
}

func (s *Service) runWorker() {
	defer s.wg.Done()
	defer s.drainQueueOnShutdown()

	for {
		select {
		case <-s.workerCtx.Done():
			return
		case job := <-s.queue:
			s.processJob(job)
		}
	}
}

func (s *Service) drainQueueOnShutdown() {
	for {
		select {
		case job := <-s.queue:
			job.respCh <- jobResult{err: ErrServiceShuttingDown}
		default:
			return
		}
	}
}

func (s *Service) processJob(job *skillJob) {
	// Skip immediately if the HTTP client already disconnected while waiting in queue.
	if err := job.ctx.Err(); err != nil {
		s.logger.Info("skipping cancelled queued job",
			slog.String("platform", string(job.platform)),
			slog.String("player_id", job.playerID),
			slog.Int64("queue_wait_ms", time.Since(job.enqueuedAt).Milliseconds()),
		)
		job.respCh <- jobResult{err: err}
		return
	}

	// Re-check cache: another queued request for the same player may have just populated it.
	if cached, fetchedAt, ok := s.cache.Get(job.cacheKey); ok {
		s.logger.Info("cache hit after dequeue",
			slog.String("platform", string(job.platform)),
			slog.String("player_id", job.playerID),
			slog.Int64("queue_wait_ms", time.Since(job.enqueuedAt).Milliseconds()),
		)
		job.respCh <- jobResult{
			resp: &LookupResponse{
				Data:      cached,
				Cached:    true,
				FetchedAt: fetchedAt,
			},
		}
		return
	}

	// Re-check circuit breaker in case the previous job just tripped it.
	if allowed, retryAfter, reason := s.breaker.Allow(); !allowed {
		job.respCh <- jobResult{
			err: &CooldownError{Reason: reason, RetryAfter: retryAfter},
		}
		return
	}

	// Enforce strict minimum interval since the previous real PsyNet call.
	if !s.lastCallEnd.IsZero() {
		wait := s.minInterval - time.Since(s.lastCallEnd)
		if wait > 0 {
			timer := time.NewTimer(wait)
			select {
			case <-timer.C:
			case <-job.ctx.Done():
				if !timer.Stop() {
					select {
					case <-timer.C:
					default:
					}
				}
				s.logger.Info("client cancelled during pacing wait",
					slog.String("platform", string(job.platform)),
					slog.String("player_id", job.playerID),
					slog.Int64("queue_wait_ms", time.Since(job.enqueuedAt).Milliseconds()),
				)
				job.respCh <- jobResult{err: job.ctx.Err()}
				return
			case <-s.workerCtx.Done():
				if !timer.Stop() {
					select {
					case <-timer.C:
					default:
					}
				}
				job.respCh <- jobResult{err: ErrServiceShuttingDown}
				return
			}
		}
	}

	dispatchTime := time.Now()
	queueWaitMs := dispatchTime.Sub(job.enqueuedAt).Milliseconds()
	var sinceLastMs int64 = -1
	if !s.lastCallStart.IsZero() {
		sinceLastMs = dispatchTime.Sub(s.lastCallStart).Milliseconds()
	}

	s.logger.Info("dispatching request to psynet",
		slog.String("platform", string(job.platform)),
		slog.String("player_id", job.playerID),
		slog.Int64("queue_wait_ms", queueWaitMs),
		slog.Int64("ms_since_last_call", sinceLastMs),
		slog.String("dispatched_at_utc", dispatchTime.UTC().Format(time.RFC3339Nano)),
	)

	// Derive a call context bounded by both client cancellation and upstream timeout.
	callCtx, cancel := context.WithTimeout(job.ctx, s.reqTimeout)
	defer cancel()

	// Cancel upstream call if the whole service is shutting down.
	stopWatch := context.AfterFunc(s.workerCtx, cancel)
	defer stopWatch()

	s.lastCallStart = dispatchTime
	result, err := s.client.GetPlayerSkill(callCtx, job.platform, job.playerID)
	s.lastCallEnd = time.Now()

	if err != nil {
		// If the caller disconnected, propagate context cancellation cleanly.
		if job.ctx.Err() != nil {
			job.respCh <- jobResult{err: job.ctx.Err()}
			return
		}

		classified := psynet.ClassifyError(err)
		switch classified.Kind {
		case psynet.ErrKindRateLimit:
			cooldown := s.breaker.TripRateLimit(classified.RetryAfter)
			s.logger.Error("psynet rate limit reached; circuit breaker activated",
				slog.String("error_kind", string(classified.Kind)),
				slog.Int("cooldown_seconds", RetryAfterSeconds(cooldown)),
				slog.String("detail", classified.Message),
			)
			job.respCh <- jobResult{
				err: &CooldownError{Reason: classified.Kind, RetryAfter: cooldown, Cause: classified},
			}
			return

		case psynet.ErrKindVersionMismatch:
			cooldown := s.breaker.TripAuthOrVersion(classified.Kind)
			s.logger.Error("PSYNET VERSION/BUILD REJECTED: Rocket League likely released a new patch; pausing upstream retries",
				slog.String("error_kind", string(classified.Kind)),
				slog.Int("cooldown_seconds", RetryAfterSeconds(cooldown)),
				slog.String("action_required", "Auto-checking dank/rlapi on GitHub (or set RL_GAME_VERSION, RL_FEATURE_SET, RL_BUILD_SECRET in .env)"),
				slog.Any("cause", err),
			)
			if s.onVersionMismatch != nil {
				s.onVersionMismatch()
			}
			job.respCh <- jobResult{
				err: &CooldownError{Reason: classified.Kind, RetryAfter: cooldown, Cause: classified},
			}
			return

		case psynet.ErrKindAuthFailed:
			cooldown := s.breaker.TripAuthOrVersion(classified.Kind)
			s.logger.Error("EPIC/PSYNET AUTHENTICATION FAILED: pausing upstream retries to prevent account lockouts",
				slog.String("error_kind", string(classified.Kind)),
				slog.Int("cooldown_seconds", RetryAfterSeconds(cooldown)),
				slog.String("action_required", "Verify secondary Epic account status or regenerate session via -auth-device / -auth-code"),
				slog.Any("cause", err),
			)
			job.respCh <- jobResult{
				err: &CooldownError{Reason: classified.Kind, RetryAfter: cooldown, Cause: classified},
			}
			return

		default:
			s.logger.Warn("psynet query failed",
				slog.String("platform", string(job.platform)),
				slog.String("player_id", job.playerID),
				slog.String("error_kind", string(classified.Kind)),
				slog.Any("err", err),
			)
			job.respCh <- jobResult{err: classified}
			return
		}
	}

	fetchedAt := time.Now().UTC()
	s.breaker.RecordSuccess()
	s.cache.Set(job.cacheKey, result, fetchedAt)

	s.logger.Info("psynet query succeeded",
		slog.String("platform", string(job.platform)),
		slog.String("player_id", job.playerID),
		slog.Int("playlists_count", len(result.Playlists)),
		slog.Int64("psynet_duration_ms", time.Since(dispatchTime).Milliseconds()),
	)

	job.respCh <- jobResult{
		resp: &LookupResponse{
			Data:      result,
			Cached:    false,
			FetchedAt: fetchedAt,
		},
	}
}

func makeCacheKey(platform rlapi.Platform, playerID string) string {
	return string(platform) + "|" + strings.ToLower(strings.TrimSpace(playerID))
}
