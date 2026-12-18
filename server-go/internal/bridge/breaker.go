package bridge

import (
	"math"
	"sync"
	"time"

	"rocketstats-bridge/internal/psynet"
)

// BreakerStatus is a sanitized snapshot safe to expose via GET /health.
type BreakerStatus struct {
	InCooldown        bool
	Reason            psynet.ErrorKind
	RetryAfterSeconds int
	CooldownUntilUTC  string
}

// CircuitBreaker pauses upstream PsyNet calls after rate-limit, auth, or version failures.
type CircuitBreaker struct {
	mu                sync.RWMutex
	rateLimitCooldown time.Duration
	authCooldown      time.Duration
	now               func() time.Time

	openUntil        time.Time
	reason           psynet.ErrorKind
	consecutiveTrips int
}

// NewCircuitBreaker constructs a circuit breaker with configurable cooldown windows.
func NewCircuitBreaker(rateLimitCooldown, authCooldown time.Duration, clock func() time.Time) *CircuitBreaker {
	if clock == nil {
		clock = time.Now
	}
	return &CircuitBreaker{
		rateLimitCooldown: rateLimitCooldown,
		authCooldown:      authCooldown,
		now:               clock,
	}
}

// Allow checks whether an upstream call is currently permitted.
// If not permitted, returns (false, remainingCooldown, reason).
func (b *CircuitBreaker) Allow() (bool, time.Duration, psynet.ErrorKind) {
	now := b.now()

	b.mu.RLock()
	openUntil := b.openUntil
	reason := b.reason
	b.mu.RUnlock()

	if now.Before(openUntil) {
		return false, openUntil.Sub(now), reason
	}
	return true, 0, ""
}

// TripRateLimit opens the breaker for an escalating cooldown (1x -> 2x -> 3x base cooldown).
func (b *CircuitBreaker) TripRateLimit(explicitRetryAfter time.Duration) time.Duration {
	now := b.now()

	b.mu.Lock()
	defer b.mu.Unlock()

	b.consecutiveTrips++
	multiplier := b.consecutiveTrips
	if multiplier > 3 {
		multiplier = 3
	}

	cooldown := b.rateLimitCooldown * time.Duration(multiplier)
	if explicitRetryAfter > cooldown {
		cooldown = explicitRetryAfter
	}
	if cooldown <= 0 {
		cooldown = 5 * time.Minute
	}

	b.reason = psynet.ErrKindRateLimit
	b.openUntil = now.Add(cooldown)
	return cooldown
}

// TripAuthOrVersion opens the breaker to halt aggressive retries after auth or game-patch failures.
func (b *CircuitBreaker) TripAuthOrVersion(kind psynet.ErrorKind) time.Duration {
	now := b.now()

	b.mu.Lock()
	defer b.mu.Unlock()

	cooldown := b.authCooldown
	if cooldown <= 0 {
		cooldown = 10 * time.Minute
	}

	b.consecutiveTrips++
	b.reason = kind
	b.openUntil = now.Add(cooldown)
	return cooldown
}

// RecordSuccess clears any consecutive rate-limit escalation after a healthy upstream call.
func (b *CircuitBreaker) RecordSuccess() {
	b.mu.Lock()
	b.consecutiveTrips = 0
	b.reason = ""
	b.openUntil = time.Time{}
	b.mu.Unlock()
}

// Status returns the current cooldown state for health reporting.
func (b *CircuitBreaker) Status() BreakerStatus {
	now := b.now()

	b.mu.RLock()
	openUntil := b.openUntil
	reason := b.reason
	b.mu.RUnlock()

	if !now.Before(openUntil) {
		return BreakerStatus{}
	}

	remaining := openUntil.Sub(now)
	secs := int(math.Ceil(remaining.Seconds()))
	if secs < 1 {
		secs = 1
	}
	return BreakerStatus{
		InCooldown:        true,
		Reason:            reason,
		RetryAfterSeconds: secs,
		CooldownUntilUTC:  openUntil.UTC().Format(time.RFC3339),
	}
}
