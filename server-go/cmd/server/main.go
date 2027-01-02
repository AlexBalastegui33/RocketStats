package main

import (
	"bufio"
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"rocketstats-bridge/internal/bridge"
	"rocketstats-bridge/internal/config"
	"rocketstats-bridge/internal/httpapi"
	"rocketstats-bridge/internal/psynet"
)

func main() {
	envFile := flag.String("env", ".env", "Path to optional .env configuration file")
	authDevice := flag.Bool("auth-device", false, "Run interactive Epic Games Device Authorization flow and save session")
	authCode := flag.Bool("auth-code", false, "Run interactive Epic Games browser authorization-code flow and save session")
	flag.Parse()

	if err := config.LoadDotEnv(*envFile); err != nil {
		fmt.Fprintf(os.Stderr, "error loading env file %q: %v\n", *envFile, err)
		os.Exit(1)
	}

	if *authDevice {
		runDeviceAuth()
		return
	}
	if *authCode {
		runCodeAuth()
		return
	}

	cfg, err := config.Load(true)
	if err != nil {
		fmt.Fprintf(os.Stderr, "configuration error: %v\n", err)
		os.Exit(1)
	}

	logger := newLogger(cfg.LogLevel, cfg.LogFormat)
	slog.SetDefault(logger)

	rlClient := psynet.NewRLAPIClient(psynet.RLAPIConfig{
		SessionFile:            cfg.EpicSessionFile,
		InitialAuthCode:        cfg.EpicAuthCode,
		GameVersion:            cfg.RLGameVersion,
		FeatureSet:             cfg.RLFeatureSet,
		BuildSecret:            cfg.RLBuildSecret,
		SessionRefreshInterval: cfg.SessionRefreshInterval,
		Logger:                 logger,
	})

	gameVer, featSet, customSecret := rlClient.ActiveBuildMetadata()
	logger.Info("starting rocketstats-bridge",
		slog.String("listen_addr", cfg.ListenAddr()),
		slog.Int64("min_request_interval_ms", cfg.MinRequestInterval.Milliseconds()),
		slog.Int("cache_ttl_seconds", int(cfg.CacheTTL.Seconds())),
		slog.Int("max_queue_size", cfg.MaxQueueSize),
		slog.Int("rate_limit_cooldown_seconds", int(cfg.RateLimitCooldown.Seconds())),
		slog.Int("auth_error_cooldown_seconds", int(cfg.AuthErrorCooldown.Seconds())),
		slog.String("epic_session_file", cfg.EpicSessionFile),
		slog.String("allowed_players_file", cfg.AllowedPlayersFile),
		slog.String("rl_game_version", gameVer),
		slog.String("rl_feature_set", featSet),
		slog.Bool("custom_build_secret", customSecret),
	)

	// Fail fast with a clear message if no Epic session exists and no bootstrap code was provided.
	if _, statErr := os.Stat(cfg.EpicSessionFile); errors.Is(statErr, os.ErrNotExist) && cfg.EpicAuthCode == "" {
		logger.Error("Epic Games session file not found; authenticate once before starting the server",
			slog.String("epic_session_file", cfg.EpicSessionFile),
			slog.String("recommended_command", "./rocketstats-bridge -auth-device"),
			slog.String("alternative_command", "./rocketstats-bridge -auth-code"),
		)
		os.Exit(1)
	}

	svc := bridge.NewService(rlClient, bridge.ServiceConfig{
		MinRequestInterval:   cfg.MinRequestInterval,
		CacheTTL:             cfg.CacheTTL,
		MaxQueueSize:         cfg.MaxQueueSize,
		PsyNetRequestTimeout: cfg.PsyNetRequestTimeout,
		RateLimitCooldown:    cfg.RateLimitCooldown,
		AuthErrorCooldown:    cfg.AuthErrorCooldown,
		Logger:               logger,
	})

	appCtx, stopSignals := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stopSignals()

	versionUpdater := psynet.NewVersionAutoUpdater(appCtx, psynet.VersionAutoUpdaterConfig{
		Target:        rlClient,
		EnvFilePath:   *envFile,
		RetryInterval: psynet.DefaultVersionRetryInterval,
		OnUpdated: func(info psynet.BuildInfo) {
			svc.ClearCooldown()
		},
		Logger: logger,
	})
	rlClient.SetOnVersionMismatch(versionUpdater.NotifyVersionMismatch)
	svc.SetOnVersionMismatch(versionUpdater.NotifyVersionMismatch)

	// Attempt initial connection to PsyNet so auth/version issues are visible immediately.
	initCtx, cancelInit := context.WithTimeout(appCtx, 20*time.Second)
	if err := rlClient.Connect(initCtx); err != nil {
		svc.RecordStartupFailure(err)
	}
	cancelInit()

	rlClient.StartSessionKeeper(appCtx)

	auth := httpapi.NewAuthenticator(cfg.BridgeAPIKey, cfg.ClientKeysFile, cfg.ClientRequestsPerMinute, logger)
	allowlist := httpapi.NewAllowlist(cfg.AllowedPlayersFile, logger)
	apiServer := httpapi.NewServer(svc, auth, logger, allowlist)
	httpServer := &http.Server{
		Addr:              cfg.ListenAddr(),
		Handler:           apiServer.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       10 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	serverErrCh := make(chan error, 1)
	go func() {
		logger.Info("http server listening", slog.String("addr", cfg.ListenAddr()))
		if err := httpServer.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			serverErrCh <- err
		}
		close(serverErrCh)
	}()

	select {
	case <-appCtx.Done():
		logger.Info("shutdown signal received; starting graceful shutdown")
	case err := <-serverErrCh:
		if err != nil {
			logger.Error("http server stopped unexpectedly", slog.Any("err", err))
		}
	}

	shutdownCtx, cancelShutdown := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancelShutdown()

	if err := httpServer.Shutdown(shutdownCtx); err != nil {
		logger.Error("http server graceful shutdown error", slog.Any("err", err))
	}
	versionUpdater.Close()
	if err := svc.Close(); err != nil {
		logger.Warn("error while closing bridge service", slog.Any("err", err))
	}

	logger.Info("rocketstats-bridge stopped cleanly")
}

func runDeviceAuth() {
	cfg, err := config.Load(false)
	if err != nil {
		fmt.Fprintf(os.Stderr, "configuration error: %v\n", err)
		os.Exit(1)
	}

	fmt.Println("=== Autenticacion Epic Games (Device Flow) ===")
	fmt.Println("Usa tu cuenta SECUNDARIA dedicada de Epic Games.")
	sess, err := psynet.RunDeviceAuthFlow(cfg.EpicSessionFile, func(uri, code string) {
		fmt.Printf("\n1. Abre esta URL en tu navegador:\n   %s\n", uri)
		fmt.Printf("2. Introduce este codigo:\n   %s\n\n", code)
		fmt.Println("Esperando confirmacion en Epic Games...")
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "Error en autenticacion por dispositivo: %v\n", err)
		os.Exit(1)
	}

	fmt.Printf("Sesion guardada correctamente (permisos 0600) en: %s\n", cfg.EpicSessionFile)
	if sess.AccountID != "" {
		fmt.Printf("Epic Account ID: %s\n", sess.AccountID)
	}
}

func runCodeAuth() {
	cfg, err := config.Load(false)
	if err != nil {
		fmt.Fprintf(os.Stderr, "configuration error: %v\n", err)
		os.Exit(1)
	}

	fmt.Println("=== Autenticacion Epic Games (Authorization Code) ===")
	fmt.Println("1. Inicia sesion con tu cuenta SECUNDARIA en tu navegador y abre esta URL:")
	fmt.Printf("\n   %s\n\n", psynet.EGSAuthURL())
	fmt.Println("2. Copia el valor de \"authorizationCode\" del JSON que aparece en pantalla.")
	fmt.Print("3. Pega el authorizationCode aqui y pulsa Enter: ")

	reader := bufio.NewReader(os.Stdin)
	line, err := reader.ReadString('\n')
	if err != nil && len(line) == 0 {
		fmt.Fprintf(os.Stderr, "Error leyendo codigo: %v\n", err)
		os.Exit(1)
	}
	code := strings.TrimSpace(line)
	if code == "" {
		fmt.Fprintln(os.Stderr, "El authorizationCode no puede estar vacio.")
		os.Exit(1)
	}

	sess, err := psynet.CompleteCodeAuthFlow(cfg.EpicSessionFile, code)
	if err != nil {
		fmt.Fprintf(os.Stderr, "Error autenticando con authorizationCode: %v\n", err)
		os.Exit(1)
	}

	fmt.Printf("Sesion guardada correctamente (permisos 0600) en: %s\n", cfg.EpicSessionFile)
	if sess.DisplayName != "" {
		fmt.Printf("Cuenta: %s (%s)\n", sess.DisplayName, sess.AccountID)
	}
}

func newLogger(level slog.Level, format string) *slog.Logger {
	opts := &slog.HandlerOptions{Level: level}
	if format == "json" {
		return slog.New(slog.NewJSONHandler(os.Stdout, opts))
	}
	return slog.New(slog.NewTextHandler(os.Stdout, opts))
}
