package httpapi

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/dank/rlapi"

	"rocketstats-bridge/internal/bridge"
	"rocketstats-bridge/internal/psynet"
)

// Server wires HTTP endpoints to the bridge.Service.
type Server struct {
	service   *bridge.Service
	allowlist *Allowlist
	logger    *slog.Logger
	handler   http.Handler
}

// NewServer constructs the HTTP router with /health and authenticated /v1/mmr.
func NewServer(service *bridge.Service, auth *Authenticator, logger *slog.Logger, allowlist ...*Allowlist) *Server {
	if logger == nil {
		logger = slog.Default()
	}

	var al *Allowlist
	if len(allowlist) > 0 {
		al = allowlist[0]
	}

	s := &Server{
		service:   service,
		allowlist: al,
		logger:    logger,
	}

	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", s.handleHealth)
	mux.Handle("GET /v1/mmr", requireAPIKey(auth, logger, http.HandlerFunc(s.handleGetMMR)))

	s.handler = requestLogger(logger, mux)
	return s
}

// Handler returns the root http.Handler.
func (s *Server) Handler() http.Handler {
	return s.handler
}

type healthResponse struct {
	Status            string `json:"status"`
	InCooldown        bool   `json:"in_cooldown"`
	CooldownReason    string `json:"cooldown_reason,omitempty"`
	RetryAfterSeconds int    `json:"retry_after_seconds,omitempty"`
	CooldownUntilUTC  string `json:"cooldown_until_utc,omitempty"`
	QueueDepth        int    `json:"queue_depth"`
	QueueCapacity     int    `json:"queue_capacity"`
	AllowlistEnabled  bool   `json:"allowlist_enabled"`
	AllowlistEntries  int    `json:"allowlist_entries,omitempty"`
	UptimeSeconds     int64  `json:"uptime_seconds"`
	TimestampUTC      string `json:"timestamp_utc"`
}

func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	snap := s.service.Health()
	writeJSON(w, http.StatusOK, healthResponse{
		Status:            snap.Status,
		InCooldown:        snap.InCooldown,
		CooldownReason:    snap.CooldownReason,
		RetryAfterSeconds: snap.RetryAfterSeconds,
		CooldownUntilUTC:  snap.CooldownUntilUTC,
		QueueDepth:        snap.QueueDepth,
		QueueCapacity:     snap.QueueCapacity,
		AllowlistEnabled:  s.allowlist.Enabled(),
		AllowlistEntries:  s.allowlist.Count(),
		UptimeSeconds:     snap.UptimeSeconds,
		TimestampUTC:      time.Now().UTC().Format(time.RFC3339),
	})
}

type mmrResponse struct {
	Platform       string                 `json:"platform"`
	PlayerID       string                 `json:"player_id"`
	PsyNetPlayerID string                 `json:"psynet_player_id"`
	Cached         bool                   `json:"cached"`
	FetchedAtUTC   string                 `json:"fetched_at_utc"`
	TimestampUTC   string                 `json:"timestamp_utc"`
	RewardLevels   psynet.RewardLevels    `json:"reward_levels"`
	Playlists      []psynet.PlaylistSkill `json:"playlists"`
}

func (s *Server) handleGetMMR(w http.ResponseWriter, r *http.Request) {
	platform, playerID, err := parsePlayerQuery(r)
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}

	// The username is chosen by the client, so it is only logged, never used to authorize.
	username := strings.TrimSpace(r.URL.Query().Get("username"))
	if username == "" {
		username = strings.TrimSpace(r.URL.Query().Get("name"))
	}

	if s.allowlist != nil && !s.allowlist.Allow(platform, playerID) {
		s.logger.Warn("request rejected by player allowlist",
			slog.String("platform", string(platform)),
			slog.String("player_id", playerID),
			slog.String("username", username),
			slog.String("remote_addr", r.RemoteAddr),
		)
		writeJSONError(w, http.StatusForbidden, "forbidden", "player is not in the allowed list")
		return
	}

	s.logger.Info("incoming mmr request",
		slog.String("platform", string(platform)),
		slog.String("player_id", playerID),
		slog.String("username", username),
		slog.String("remote_addr", r.RemoteAddr),
	)

	res, err := s.service.LookupPlayer(r.Context(), platform, playerID)
	if err != nil {
		s.writeLookupError(w, r, err)
		return
	}

	writeJSON(w, http.StatusOK, mmrResponse{
		Platform:       res.Data.Platform,
		PlayerID:       res.Data.PlayerID,
		PsyNetPlayerID: res.Data.PsyNetPlayerID,
		Cached:         res.Cached,
		FetchedAtUTC:   res.FetchedAt.UTC().Format(time.RFC3339),
		TimestampUTC:   time.Now().UTC().Format(time.RFC3339),
		RewardLevels:   res.Data.RewardLevels,
		Playlists:      res.Data.Playlists,
	})
}

func (s *Server) writeLookupError(w http.ResponseWriter, r *http.Request, err error) {
	if errors.Is(err, context.Canceled) && r.Context().Err() != nil {
		// Client closed the connection before receiving a response.
		return
	}

	var cooldownErr *bridge.CooldownError
	if errors.As(err, &cooldownErr) {
		retrySecs := bridge.RetryAfterSeconds(cooldownErr.RetryAfter)
		w.Header().Set("Retry-After", strconv.Itoa(retrySecs))
		if cooldownErr.Reason == psynet.ErrKindRateLimit {
			writeJSONError(w, http.StatusTooManyRequests, "rate_limit_cooldown", cooldownErr.Error())
			return
		}
		writeJSONError(w, http.StatusServiceUnavailable, string(cooldownErr.Reason), cooldownErr.Error())
		return
	}

	if errors.Is(err, bridge.ErrQueueFull) {
		w.Header().Set("Retry-After", "5")
		writeJSONError(w, http.StatusServiceUnavailable, "queue_full", "server queue is full; try again shortly")
		return
	}

	if errors.Is(err, bridge.ErrServiceShuttingDown) {
		w.Header().Set("Retry-After", "5")
		writeJSONError(w, http.StatusServiceUnavailable, "shutting_down", "server is shutting down")
		return
	}

	var psyErr *psynet.PsyNetError
	if errors.As(err, &psyErr) {
		switch psyErr.Kind {
		case psynet.ErrKindNotFound:
			writeJSONError(w, http.StatusNotFound, "player_not_found", psyErr.Message)
			return
		case psynet.ErrKindTimeout:
			writeJSONError(w, http.StatusGatewayTimeout, "upstream_timeout", psyErr.Message)
			return
		default:
			writeJSONError(w, http.StatusBadGateway, string(psyErr.Kind), "upstream PsyNet query failed")
			return
		}
	}

	if errors.Is(err, context.DeadlineExceeded) {
		writeJSONError(w, http.StatusGatewayTimeout, "timeout", "request timed out waiting for PsyNet")
		return
	}

	writeJSONError(w, http.StatusBadGateway, "upstream_error", "upstream PsyNet query failed")
}

// parsePlayerQuery supports either:
//   - ?platform=epic&id=<account_id>
//   - ?player_id=Epic|<account_id>|0
func parsePlayerQuery(r *http.Request) (rlapi.Platform, string, error) {
	q := r.URL.Query()
	rawPlatform := strings.TrimSpace(q.Get("platform"))
	rawID := strings.TrimSpace(q.Get("id"))

	if rawPlatform == "" && rawID == "" {
		if combined := strings.TrimSpace(q.Get("player_id")); combined != "" {
			parsedPlatform, parsedID, err := rlapi.ParsePlayerID(combined)
			if err != nil {
				return "", "", errors.New("invalid player_id format; expected Platform|ID|0 or use platform & id query params")
			}
			rawPlatform = string(parsedPlatform)
			rawID = strings.TrimSpace(parsedID)
		}
	}

	if rawPlatform == "" || rawID == "" {
		return "", "", errors.New("query parameters 'platform' and 'id' are required (e.g. ?platform=epic&id=<account_id>)")
	}

	if strings.Contains(rawID, "|") || len(rawID) > 128 {
		return "", "", errors.New("invalid 'id' parameter")
	}

	platform, err := psynet.NormalizePlatform(rawPlatform)
	if err != nil {
		return "", "", err
	}
	return platform, rawID, nil
}

type errorBody struct {
	Error        string `json:"error"`
	Message      string `json:"message"`
	TimestampUTC string `json:"timestamp_utc"`
}

func writeJSONError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, errorBody{
		Error:        code,
		Message:      message,
		TimestampUTC: time.Now().UTC().Format(time.RFC3339),
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}
