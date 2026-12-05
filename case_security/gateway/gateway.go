package main

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"regexp"
	"strings"
)

const maxRequestBytes = 4096

type grants struct {
	registerFile bool
	checkModel   bool
}

type ingestCheck struct {
	FileType  string `json:"file_type"`
	SizeBytes int64  `json:"size_bytes"`
}

type modelCheck struct {
	Provider string `json:"provider"`
	Purpose  string `json:"purpose"`
}

type decision struct {
	Decision  string `json:"decision"`
	Reason    string `json:"reason"`
	Forwarded bool   `json:"forwarded"`
}

type gateway struct {
	caseID       string
	tokenDigest  [sha256.Size]byte
	grants       grants
	maxFileBytes int64
	providers    map[string]bool
	workers      chan struct{}
	audit        func(route, decisionCode, reason string)
}

var safeID = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`)

func newGateway(caseID, token string, permissions grants, maxFileBytes int64, providers []string,
	maxConcurrent int, audit func(string, string, string)) (*gateway, error) {
	if !safeID.MatchString(caseID) || len(token) < 32 || len(token) > 256 ||
		strings.ContainsAny(token, " \r\n\t") || maxFileBytes < 1 || maxConcurrent < 1 {
		return nil, errors.New("invalid_gateway_configuration")
	}
	providerSet := make(map[string]bool, len(providers))
	for _, provider := range providers {
		if !safeID.MatchString(provider) {
			return nil, errors.New("invalid_provider_configuration")
		}
		providerSet[provider] = true
	}
	return &gateway{
		caseID: caseID, tokenDigest: sha256.Sum256([]byte(token)), grants: permissions,
		maxFileBytes: maxFileBytes, providers: providerSet,
		workers: make(chan struct{}, maxConcurrent), audit: audit,
	}, nil
}

func (g *gateway) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		g.respond(w, "health", http.StatusOK, "ready", "shadow_mode")
	})
	mux.HandleFunc("POST /v1/cases/{caseID}/ingest/check", g.scoped("ingest_check", g.grants.registerFile, g.ingest))
	mux.HandleFunc("POST /v1/cases/{caseID}/model/check", g.scoped("model_check", g.grants.checkModel, g.model))
	return mux
}

func (g *gateway) scoped(route string, permitted bool, handle http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		authorization := r.Header.Values("Authorization")
		if len(authorization) != 1 {
			g.respond(w, route, http.StatusUnauthorized, "denied", "authentication_required")
			return
		}
		scheme, token, ok := strings.Cut(authorization[0], " ")
		digest := sha256.Sum256([]byte(token))
		if !ok || !strings.EqualFold(scheme, "Bearer") ||
			subtle.ConstantTimeCompare(g.tokenDigest[:], digest[:]) != 1 {
			g.respond(w, route, http.StatusUnauthorized, "denied", "authentication_required")
			return
		}
		if r.PathValue("caseID") != g.caseID || !permitted {
			g.respond(w, route, http.StatusForbidden, "denied", "case_or_action_not_authorized")
			return
		}
		if r.URL.RawQuery != "" {
			g.respond(w, route, http.StatusBadRequest, "denied", "unsupported_request_fields")
			return
		}
		select {
		case g.workers <- struct{}{}:
			defer func() { <-g.workers }()
			handle(w, r)
		default:
			g.respond(w, route, http.StatusTooManyRequests, "denied", "concurrency_limit")
		}
	}
}

func (g *gateway) ingest(w http.ResponseWriter, r *http.Request) {
	var input ingestCheck
	if status, reason := decodeRequest(w, r, &input); status != 0 {
		g.respond(w, "ingest_check", status, "denied", reason)
		return
	}
	switch input.FileType {
	case "pdf", "docx", "xlsx":
	default:
		g.respond(w, "ingest_check", http.StatusUnsupportedMediaType, "denied", "unsupported_document_type")
		return
	}
	if input.SizeBytes < 1 || input.SizeBytes > g.maxFileBytes {
		g.respond(w, "ingest_check", http.StatusRequestEntityTooLarge, "denied", "file_size_limit")
		return
	}
	g.respond(w, "ingest_check", http.StatusOK, "eligible", "local_preflight_required")
}

func (g *gateway) model(w http.ResponseWriter, r *http.Request) {
	var input modelCheck
	if status, reason := decodeRequest(w, r, &input); status != 0 {
		g.respond(w, "model_check", status, "denied", reason)
		return
	}
	if !g.providers[input.Provider] {
		g.respond(w, "model_check", http.StatusForbidden, "denied", "provider_not_authorized")
		return
	}
	switch input.Purpose {
	case "embedding", "extraction", "selection", "judgement", "review", "rerank",
		"translation", "critic", "verification", "visual":
	default:
		g.respond(w, "model_check", http.StatusForbidden, "denied", "purpose_not_authorized")
		return
	}
	g.respond(w, "model_check", http.StatusOK, "eligible", "outbound_disabled")
}

func decodeRequest(w http.ResponseWriter, r *http.Request, target any) (int, string) {
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || mediaType != "application/json" || r.Header.Get("Content-Encoding") != "" {
		return http.StatusUnsupportedMediaType, "expected_json"
	}
	if r.ContentLength > maxRequestBytes {
		return http.StatusRequestEntityTooLarge, "body_size_limit"
	}
	body := http.MaxBytesReader(w, r.Body, maxRequestBytes)
	defer body.Close()
	decoder := json.NewDecoder(body)
	decoder.DisallowUnknownFields()
	err = decoder.Decode(target)
	if err == nil {
		var extra any
		err = decoder.Decode(&extra)
		if errors.Is(err, io.EOF) {
			return 0, ""
		}
	}
	var sizeError *http.MaxBytesError
	if errors.As(err, &sizeError) {
		return http.StatusRequestEntityTooLarge, "body_size_limit"
	}
	return http.StatusBadRequest, "invalid_request"
}

func (g *gateway) respond(w http.ResponseWriter, route string, status int, outcome, reason string) {
	if g.audit != nil {
		g.audit(route, outcome, reason)
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(decision{Decision: outcome, Reason: reason, Forwarded: false})
}
