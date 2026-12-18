package psynet

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/dank/rlapi"
)

// ErrorKind categorizes errors coming from PsyNet or Epic Games authentication.
type ErrorKind string

const (
	ErrKindRateLimit       ErrorKind = "rate_limit"
	ErrKindVersionMismatch ErrorKind = "version_mismatch"
	ErrKindAuthFailed      ErrorKind = "auth_failed"
	ErrKindNotFound        ErrorKind = "not_found"
	ErrKindConnection      ErrorKind = "connection"
	ErrKindTimeout         ErrorKind = "timeout"
	ErrKindUpstream        ErrorKind = "upstream"
)

// PsyNetError wraps an upstream error with a normalized ErrorKind.
type PsyNetError struct {
	Kind       ErrorKind
	Message    string
	RetryAfter time.Duration
	Cause      error
}

func (e *PsyNetError) Error() string {
	if e.Message != "" {
		return fmt.Sprintf("%s: %s", e.Kind, e.Message)
	}
	if e.Cause != nil {
		return fmt.Sprintf("%s: %v", e.Kind, e.Cause)
	}
	return string(e.Kind)
}

func (e *PsyNetError) Unwrap() error {
	return e.Cause
}

// ClassifyError inspects an error returned by rlapi / PsyNet / EGS and categorizes it.
// If err is already a *PsyNetError it is returned as-is.
func ClassifyError(err error) *PsyNetError {
	if err == nil {
		return nil
	}

	var existing *PsyNetError
	if errors.As(err, &existing) {
		return existing
	}

	if errors.Is(err, context.DeadlineExceeded) {
		return &PsyNetError{Kind: ErrKindTimeout, Message: "upstream request timed out", Cause: err}
	}

	if errors.Is(err, rlapi.ErrConnectionClosed) {
		return &PsyNetError{Kind: ErrKindConnection, Message: "psynet websocket connection closed", Cause: err}
	}

	lower := strings.ToLower(err.Error())

	switch {
	case containsAny(lower,
		"calllimitreached",
		"call limit",
		"ratelimit",
		"rate limit",
		"too many requests",
		"429",
		"throttl",
	):
		return &PsyNetError{
			Kind:    ErrKindRateLimit,
			Message: "PsyNet call limit / rate limit reached",
			Cause:   err,
		}

	case containsAny(lower,
		"versionmismatch",
		"version mismatch",
		"invalidversion",
		"invalid version",
		"updaterequired",
		"update required",
		"outdated",
		"buildsecret",
		"build secret",
		"invalidbuild",
		"invalid build",
		"featureset",
		"feature set",
		"clientversion",
		"client version",
		"unsupported version",
	):
		return &PsyNetError{
			Kind:    ErrKindVersionMismatch,
			Message: "Rocket League game version, FeatureSet or PsyBuildSecret rejected by PsyNet (likely a new game patch)",
			Cause:   err,
		}

	case containsAny(lower,
		"authfailed",
		"auth failed",
		"authentication failed",
		"invalidauth",
		"invalid auth",
		"authticket",
		"auth ticket",
		"notauthenticated",
		"not authenticated",
		"unauthorized",
		"invalid_grant",
		"invalid_token",
		"token expired",
		"lastchanceauthban",
		"401",
		"403",
		"no epic session",
	):
		return &PsyNetError{
			Kind:    ErrKindAuthFailed,
			Message: "Epic Games / PsyNet authentication failed (session expired or credentials rejected)",
			Cause:   err,
		}

	case containsAny(lower,
		"playernotfound",
		"player not found",
		"invalidplayerid",
		"invalid player",
		"invalidparameters",
		"not found",
	):
		return &PsyNetError{
			Kind:    ErrKindNotFound,
			Message: "player not found or invalid player identifier",
			Cause:   err,
		}

	case containsAny(lower,
		"sessionnotactive",
		"session not active",
		"sessionexpired",
		"session expired",
		"serverdisconnect",
		"websocket",
		"connection lost",
		"connection closed",
		"connection reset",
		"broken pipe",
		"eof",
		"not established",
	):
		return &PsyNetError{
			Kind:    ErrKindConnection,
			Message: "PsyNet session/connection interrupted",
			Cause:   err,
		}

	default:
		return &PsyNetError{
			Kind:    ErrKindUpstream,
			Message: err.Error(),
			Cause:   err,
		}
	}
}

func containsAny(s string, patterns ...string) bool {
	for _, p := range patterns {
		if strings.Contains(s, p) {
			return true
		}
	}
	return false
}
