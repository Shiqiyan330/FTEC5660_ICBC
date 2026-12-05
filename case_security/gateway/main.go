package main

import (
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

func main() {
	caseID := os.Getenv("TRACECRED_GATEWAY_CASE")
	token := os.Getenv("TRACECRED_GATEWAY_TOKEN")
	var providers []string
	if configured := os.Getenv("TRACECRED_GATEWAY_PROVIDER_ALIASES"); configured != "" {
		providers = strings.Split(configured, ",")
	}
	permissions := grants{registerFile: true, checkModel: len(providers) > 0}
	g, err := newGateway(caseID, token, permissions, 32<<20, providers, 8,
		func(route, outcome, reason string) {
			log.Printf("route=%s decision=%s reason=%s", route, outcome, reason)
		})
	if err != nil {
		log.Fatal("gateway_configuration_error")
	}
	port := 8087
	if setting := os.Getenv("TRACECRED_GATEWAY_PORT"); setting != "" {
		port, err = strconv.Atoi(setting)
		if err != nil || port < 1 || port > 65535 {
			log.Fatal("gateway_configuration_error")
		}
	}
	listener, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
	if err != nil {
		log.Fatal("gateway_listen_failed")
	}
	server := &http.Server{
		Handler: g.handler(), ReadHeaderTimeout: 2 * time.Second, ReadTimeout: 5 * time.Second,
		WriteTimeout: 5 * time.Second, IdleTimeout: 10 * time.Second, MaxHeaderBytes: 8192,
		ErrorLog: log.New(io.Discard, "", 0),
	}
	log.Print("gateway_shadow_ready")
	if err = server.Serve(listener); !errors.Is(err, http.ErrServerClosed) {
		log.Fatal("gateway_serve_failed")
	}
}
