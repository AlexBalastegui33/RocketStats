package bridge

import (
	"sync"
	"time"

	"rocketstats-bridge/internal/psynet"
)

type cacheEntry struct {
	result    *psynet.PlayerSkillResult
	fetchedAt time.Time
	expiresAt time.Time
}

// SkillCache stores recent player skill lookups in memory with a short TTL.
type SkillCache struct {
	mu      sync.RWMutex
	ttl     time.Duration
	entries map[string]cacheEntry
	now     func() time.Time
}

// NewSkillCache constructs a TTL cache protected by sync.RWMutex.
func NewSkillCache(ttl time.Duration, clock func() time.Time) *SkillCache {
	if clock == nil {
		clock = time.Now
	}
	return &SkillCache{
		ttl:     ttl,
		entries: make(map[string]cacheEntry),
		now:     clock,
	}
}

// Get returns a defensive clone of the cached skill snapshot if still fresh.
func (c *SkillCache) Get(key string) (result *psynet.PlayerSkillResult, fetchedAt time.Time, ok bool) {
	now := c.now()

	c.mu.RLock()
	entry, exists := c.entries[key]
	c.mu.RUnlock()

	if !exists || !now.Before(entry.expiresAt) {
		return nil, time.Time{}, false
	}
	return entry.result.Clone(), entry.fetchedAt, true
}

// Set stores a player skill snapshot for the configured TTL.
func (c *SkillCache) Set(key string, result *psynet.PlayerSkillResult, fetchedAt time.Time) {
	if result == nil || c.ttl <= 0 {
		return
	}
	now := c.now()
	entry := cacheEntry{
		result:    result.Clone(),
		fetchedAt: fetchedAt,
		expiresAt: now.Add(c.ttl),
	}

	c.mu.Lock()
	c.entries[key] = entry
	// Opportunistic cleanup to keep memory bounded for small/medium user counts.
	if len(c.entries) > 256 {
		for k, v := range c.entries {
			if !now.Before(v.expiresAt) {
				delete(c.entries, k)
			}
		}
	}
	c.mu.Unlock()
}

// Len returns the number of currently stored entries (for diagnostics/tests).
func (c *SkillCache) Len() int {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return len(c.entries)
}
