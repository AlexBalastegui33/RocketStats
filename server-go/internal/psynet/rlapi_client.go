package psynet

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"sync"
	"time"

	"github.com/dank/rlapi"
)

// RLAPIConfig configures the real rlapi-backed PsyNet client.
type RLAPIConfig struct {
	SessionFile            string
	InitialAuthCode        string
	GameVersion            string
	FeatureSet             string
	BuildSecret            string
	SessionRefreshInterval time.Duration
	OnVersionMismatch      func()
	Logger                 *slog.Logger
}

// RLAPIClient wraps github.com/dank/rlapi with persistent Epic/EOS session handling,
// automatic refresh token rotation, and safe WebSocket reconnection.
type RLAPIClient struct {
	egs    *rlapi.EGS
	psynet *rlapi.PsyNet
	store  *SessionStore
	logger *slog.Logger
	cfg    RLAPIConfig

	mu                sync.Mutex
	rpc               *rlapi.PsyNetRPC
	session           *StoredSession
	activeBuildSecret string
	onVersionMismatch func()
	closed            bool

	stopKeeper context.CancelFunc
	keeperWG   sync.WaitGroup
}

// NewRLAPIClient builds a configured RLAPIClient without opening network connections yet.
func NewRLAPIClient(cfg RLAPIConfig) *RLAPIClient {
	logger := cfg.Logger
	if logger == nil {
		logger = slog.Default()
	}

	pn := rlapi.NewPsyNet()
	// IMPORTANT: Never pass a Debug-level logger to rlapi.PsyNet because rlapi logs
	// raw HTTP bodies (including AuthTicket and PsyToken) at Debug level.
	pn.SetLogger(slog.New(minLevelHandler{next: logger.Handler(), minLevel: slog.LevelWarn}))

	curVer, curFS := pn.GetVersion()
	if cfg.GameVersion != "" || cfg.FeatureSet != "" {
		if cfg.GameVersion != "" {
			curVer = cfg.GameVersion
		}
		if cfg.FeatureSet != "" {
			curFS = cfg.FeatureSet
		}
		pn.SetVersion(curVer, curFS)
	}
	if cfg.BuildSecret != "" {
		pn.SetBuildSecret(cfg.BuildSecret)
	}

	return &RLAPIClient{
		egs:               rlapi.NewEGS(),
		psynet:            pn,
		store:             NewSessionStore(cfg.SessionFile),
		logger:            logger,
		cfg:               cfg,
		activeBuildSecret: cfg.BuildSecret,
		onVersionMismatch: cfg.OnVersionMismatch,
	}
}

// SetOnVersionMismatch registers a callback invoked whenever PsyNet rejects the build version.
func (c *RLAPIClient) SetOnVersionMismatch(fn func()) {
	c.mu.Lock()
	c.onVersionMismatch = fn
	c.mu.Unlock()
}

// ActiveBuildMetadata returns the active game version, feature set, and whether a custom build secret is set.
func (c *RLAPIClient) ActiveBuildMetadata() (gameVersion, featureSet string, customSecret bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	v, fs := c.psynet.GetVersion()
	return v, fs, c.activeBuildSecret != ""
}

// ActiveBuildInfo returns the current Rocket League build constants in use by this client.
func (c *RLAPIClient) ActiveBuildInfo() BuildInfo {
	c.mu.Lock()
	defer c.mu.Unlock()
	v, fs := c.psynet.GetVersion()
	return BuildInfo{
		GameVersion: v,
		FeatureSet:  fs,
		BuildSecret: c.activeBuildSecret,
	}
}

// ApplyBuildInfo hot-updates the Rocket League game version, feature set, and build secret
// and drops any stale WebSocket so the next connect uses the new constants.
func (c *RLAPIClient) ApplyBuildInfo(info BuildInfo) {
	c.mu.Lock()
	defer c.mu.Unlock()

	if info.GameVersion != "" || info.FeatureSet != "" {
		curVer, curFS := c.psynet.GetVersion()
		if info.GameVersion != "" {
			curVer = info.GameVersion
		}
		if info.FeatureSet != "" {
			curFS = info.FeatureSet
		}
		c.psynet.SetVersion(curVer, curFS)
	}
	if info.BuildSecret != "" {
		c.psynet.SetBuildSecret(info.BuildSecret)
		c.activeBuildSecret = info.BuildSecret
	}
	if c.rpc != nil {
		_ = c.rpc.Close()
		c.rpc = nil
	}
}

// Reconnect forces a clean WebSocket reconnection to PsyNet using the active build constants.
func (c *RLAPIClient) Reconnect(ctx context.Context) error {
	_, err := c.reconnect(ctx)
	return err
}

// Connect establishes the Epic/EOS session and opens the PsyNet WebSocket connection.
func (c *RLAPIClient) Connect(ctx context.Context) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.connectLocked(ctx)
}

// StartSessionKeeper periodically refreshes the stored Epic/EOS refresh token so
// the secondary account session does not expire due to inactivity.
func (c *RLAPIClient) StartSessionKeeper(parent context.Context) {
	interval := c.cfg.SessionRefreshInterval
	if interval <= 0 {
		interval = 6 * time.Hour
	}

	ctx, cancel := context.WithCancel(parent)
	c.mu.Lock()
	c.stopKeeper = cancel
	c.mu.Unlock()

	c.keeperWG.Add(1)
	go func() {
		defer c.keeperWG.Done()
		ticker := time.NewTicker(interval)
		defer ticker.Stop()

		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				if err := c.RefreshStoredSession(ctx); err != nil {
					classified := ClassifyError(err)
					c.logger.Error("periodic epic session refresh failed; will not retry aggressively",
						slog.String("error_kind", string(classified.Kind)),
						slog.String("hint", "if auth failed, re-run with -auth-device or -auth-code"),
						slog.Any("err", err),
					)
					if classified.Kind == ErrKindVersionMismatch {
						c.mu.Lock()
						cb := c.onVersionMismatch
						c.mu.Unlock()
						if cb != nil {
							cb()
						}
					}
				} else {
					c.logger.Info("periodic epic session refresh succeeded and saved to disk")
				}
			}
		}
	}()
}

// RefreshStoredSession rotates the persisted Epic/EOS refresh token without disturbing
// an active WebSocket unless it is already disconnected.
func (c *RLAPIClient) RefreshStoredSession(ctx context.Context) error {
	c.mu.Lock()
	defer c.mu.Unlock()

	if c.closed {
		return errors.New("client closed")
	}

	sess, err := c.loadOrInitSessionLocked()
	if err != nil {
		return err
	}

	_, err = c.obtainEOSTokenLocked(sess)
	if err != nil {
		return ClassifyError(err)
	}

	// If the WebSocket had dropped while idle, reconnect it cleanly.
	if c.rpc == nil || !c.rpc.IsConnected() {
		if err := c.connectLocked(ctx); err != nil {
			return err
		}
	}
	return nil
}

// GetPlayerSkill implements PsyNetClient using rlapi's Skills/GetPlayerSkill v1 RPC.
func (c *RLAPIClient) GetPlayerSkill(ctx context.Context, platform rlapi.Platform, playerID string) (*PlayerSkillResult, error) {
	rpc, err := c.ensureConnected(ctx)
	if err != nil {
		return nil, ClassifyError(err)
	}

	rlPlayerID := rlapi.NewPlayerID(platform, playerID)
	resp, err := rpc.GetPlayerSkill(ctx, rlPlayerID)
	if err != nil {
		classified := ClassifyError(err)
		// If the persistent WebSocket dropped or PsyNet expired an idle session
		// (e.g. "SessionNotActive"), perform ONE clean reconnect and retry once.
		if classified.Kind == ErrKindConnection && ctx.Err() == nil {
			c.logger.Warn("psynet session/websocket stale during query; attempting single reconnect",
				slog.Any("cause", err),
			)
			rpc, reconnErr := c.reconnect(ctx)
			if reconnErr != nil {
				return nil, ClassifyError(reconnErr)
			}
			resp, err = rpc.GetPlayerSkill(ctx, rlPlayerID)
			if err != nil {
				return nil, ClassifyError(err)
			}
		} else {
			return nil, classified
		}
	}

	return FromRLAPISkillResponse(platform, playerID, resp), nil
}

// Close shuts down the background keeper and closes the PsyNet WebSocket cleanly.
func (c *RLAPIClient) Close() error {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return nil
	}
	c.closed = true
	stop := c.stopKeeper
	rpc := c.rpc
	c.rpc = nil
	c.mu.Unlock()

	if stop != nil {
		stop()
	}
	c.keeperWG.Wait()

	if rpc != nil {
		return rpc.Close()
	}
	return nil
}

func (c *RLAPIClient) ensureConnected(ctx context.Context) (*rlapi.PsyNetRPC, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	if c.closed {
		return nil, errors.New("psynet client is closed")
	}
	if c.rpc != nil && c.rpc.IsConnected() {
		return c.rpc, nil
	}
	if err := c.connectLocked(ctx); err != nil {
		return nil, err
	}
	return c.rpc, nil
}

func (c *RLAPIClient) reconnect(ctx context.Context) (*rlapi.PsyNetRPC, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	if c.closed {
		return nil, errors.New("psynet client is closed")
	}
	if c.rpc != nil {
		_ = c.rpc.Close()
		c.rpc = nil
	}
	if err := c.connectLocked(ctx); err != nil {
		return nil, err
	}
	return c.rpc, nil
}

func (c *RLAPIClient) connectLocked(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	sess, err := c.loadOrInitSessionLocked()
	if err != nil {
		return err
	}

	eosTok, err := c.obtainEOSTokenLocked(sess)
	if err != nil {
		return fmt.Errorf("epic/eos token exchange failed: %w", err)
	}

	accountID := eosTok.AccountID
	if accountID == "" {
		accountID = sess.AccountID
	}

	rpc, err := c.psynet.AuthPlayer(eosTok.AccessToken, accountID, sess.DisplayName)
	if err != nil {
		return fmt.Errorf("psynet AuthPlayer failed: %w", err)
	}

	if c.rpc != nil {
		_ = c.rpc.Close()
	}
	c.rpc = rpc
	c.startEventDrainer(rpc)

	ver, fs := c.psynet.GetVersion()
	c.logger.Info("connected to psynet websocket",
		slog.String("auth_mode", sess.AuthMode),
		slog.String("game_version", ver),
		slog.String("feature_set", fs),
	)
	return nil
}

func (c *RLAPIClient) startEventDrainer(rpc *rlapi.PsyNetRPC) {
	events := rpc.Events()
	go func() {
		for ev := range events {
			if ev == nil {
				return
			}
			if ev.Type == rlapi.EventTypeDisconnected {
				c.logger.Warn("psynet websocket disconnected")
				return
			}
		}
	}()
}

func (c *RLAPIClient) loadOrInitSessionLocked() (*StoredSession, error) {
	if c.session != nil && c.session.HasRefreshToken() {
		return c.session, nil
	}

	sess, err := c.store.Load()
	if err == nil {
		c.session = sess
		return sess, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("failed to load epic session file: %w", err)
	}

	// Optional non-interactive first-boot using EPIC_AUTH_CODE env var.
	if c.cfg.InitialAuthCode != "" {
		tok, authErr := c.egs.AuthenticateWithCode(c.cfg.InitialAuthCode)
		if authErr != nil {
			return nil, fmt.Errorf("failed to authenticate with EPIC_AUTH_CODE: %w", authErr)
		}
		// Clear one-time code from memory after exchanging.
		c.cfg.InitialAuthCode = ""

		newSess := &StoredSession{
			AuthMode:        AuthModeEGS,
			EGSRefreshToken: tok.RefreshToken,
			AccountID:       tok.AccountID,
			DisplayName:     tok.DisplayName,
		}
		if saveErr := c.store.Save(newSess); saveErr != nil {
			c.logger.Warn("authenticated with EPIC_AUTH_CODE but failed to persist session file", slog.Any("err", saveErr))
		}
		c.session = newSess
		return newSess, nil
	}

	return nil, fmt.Errorf("no epic session found at %q: run once with -auth-device (recommended) or -auth-code", c.store.Path())
}

func (c *RLAPIClient) obtainEOSTokenLocked(sess *StoredSession) (*rlapi.EOSTokenResponse, error) {
	// Prefer EGS refresh token flow when available (same flow as dank/rlapi examples/setup).
	if sess.AuthMode == AuthModeEGS || (sess.AuthMode == "" && sess.EGSRefreshToken != "") {
		egsTok, err := c.egs.AuthenticateWithRefreshToken(sess.EGSRefreshToken)
		if err != nil {
			// Fallback to EOS refresh token if present.
			if sess.EOSRefreshToken != "" {
				c.logger.Warn("egs refresh token failed, attempting saved eos refresh token fallback")
				return c.refreshEOSTokenLocked(sess)
			}
			return nil, fmt.Errorf("egs refresh failed: %w", err)
		}

		if egsTok.RefreshToken != "" {
			sess.EGSRefreshToken = egsTok.RefreshToken
		}
		if egsTok.AccountID != "" {
			sess.AccountID = egsTok.AccountID
		}
		if egsTok.DisplayName != "" {
			sess.DisplayName = egsTok.DisplayName
		}
		sess.AuthMode = AuthModeEGS

		exchangeCode, err := c.egs.GetExchangeCode(egsTok.AccessToken)
		if err != nil {
			_ = c.store.Save(sess)
			return nil, fmt.Errorf("egs exchange code failed: %w", err)
		}

		eosTok, err := c.egs.ExchangeEOSToken(exchangeCode)
		if err != nil {
			_ = c.store.Save(sess)
			return nil, fmt.Errorf("eos token exchange failed: %w", err)
		}

		if eosTok.RefreshToken != "" {
			sess.EOSRefreshToken = eosTok.RefreshToken
		}
		if eosTok.AccountID != "" {
			sess.AccountID = eosTok.AccountID
		}
		if saveErr := c.store.Save(sess); saveErr != nil {
			c.logger.Warn("failed to save rotated epic session to disk", slog.Any("err", saveErr))
		}
		return eosTok, nil
	}

	return c.refreshEOSTokenLocked(sess)
}

func (c *RLAPIClient) refreshEOSTokenLocked(sess *StoredSession) (*rlapi.EOSTokenResponse, error) {
	if sess.EOSRefreshToken == "" {
		return nil, errors.New("no epic session refresh token available")
	}
	eosTok, err := c.egs.RefreshEOSToken(sess.EOSRefreshToken)
	if err != nil {
		return nil, fmt.Errorf("eos refresh failed: %w", err)
	}
	if eosTok.RefreshToken != "" {
		sess.EOSRefreshToken = eosTok.RefreshToken
	}
	if eosTok.AccountID != "" {
		sess.AccountID = eosTok.AccountID
	}
	sess.AuthMode = AuthModeEOSDevice
	if saveErr := c.store.Save(sess); saveErr != nil {
		c.logger.Warn("failed to save rotated eos session to disk", slog.Any("err", saveErr))
	}
	return eosTok, nil
}

// RunDeviceAuthFlow performs the interactive OAuth 2.0 Device Authorization flow (RFC 8628)
// and persists the resulting EOS refresh token with 0600 permissions.
func RunDeviceAuthFlow(sessionPath string, onPrompt func(verificationURI, userCode string)) (*StoredSession, error) {
	egs := rlapi.NewEGS()
	device, err := egs.AuthenticateWithDevice()
	if err != nil {
		return nil, fmt.Errorf("start epic device auth: %w", err)
	}
	if onPrompt != nil {
		onPrompt(device.VerificationURI, device.UserCode)
	}

	eosTok, err := egs.WaitForDeviceAuthorization(device)
	if err != nil {
		return nil, fmt.Errorf("wait for epic device auth: %w", err)
	}

	sess := &StoredSession{
		AuthMode:        AuthModeEOSDevice,
		EOSRefreshToken: eosTok.RefreshToken,
		AccountID:       eosTok.AccountID,
	}
	store := NewSessionStore(sessionPath)
	if err := store.Save(sess); err != nil {
		return nil, err
	}
	return sess, nil
}

// EGSAuthURL returns the Epic Games browser authorization URL for the code-based flow.
func EGSAuthURL() string {
	return rlapi.NewEGS().GetAuthURL()
}

// CompleteCodeAuthFlow exchanges a one-time EGS authorization code for persistent refresh tokens
// and saves them to sessionPath with 0600 permissions.
func CompleteCodeAuthFlow(sessionPath, authCode string) (*StoredSession, error) {
	egs := rlapi.NewEGS()
	tok, err := egs.AuthenticateWithCode(authCode)
	if err != nil {
		return nil, fmt.Errorf("authenticate with code: %w", err)
	}

	sess := &StoredSession{
		AuthMode:        AuthModeEGS,
		EGSRefreshToken: tok.RefreshToken,
		AccountID:       tok.AccountID,
		DisplayName:     tok.DisplayName,
	}

	if exCode, err := egs.GetExchangeCode(tok.AccessToken); err == nil {
		if eosTok, err := egs.ExchangeEOSToken(exCode); err == nil && eosTok.RefreshToken != "" {
			sess.EOSRefreshToken = eosTok.RefreshToken
		}
	}

	store := NewSessionStore(sessionPath)
	if err := store.Save(sess); err != nil {
		return nil, err
	}
	return sess, nil
}

// minLevelHandler filters out log records below minLevel before forwarding to next.
type minLevelHandler struct {
	next     slog.Handler
	minLevel slog.Level
}

func (h minLevelHandler) Enabled(ctx context.Context, level slog.Level) bool {
	if level < h.minLevel {
		return false
	}
	return h.next.Enabled(ctx, level)
}

func (h minLevelHandler) Handle(ctx context.Context, r slog.Record) error {
	if r.Level < h.minLevel {
		return nil
	}
	return h.next.Handle(ctx, r)
}

func (h minLevelHandler) WithAttrs(attrs []slog.Attr) slog.Handler {
	return minLevelHandler{next: h.next.WithAttrs(attrs), minLevel: h.minLevel}
}

func (h minLevelHandler) WithGroup(name string) slog.Handler {
	return minLevelHandler{next: h.next.WithGroup(name), minLevel: h.minLevel}
}
