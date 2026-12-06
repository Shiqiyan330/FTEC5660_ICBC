package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	maxForwardRequestBytes  = 512 * 1024
	maxForwardResponseBytes = 256 * 1024
	maxForwardHeaderBytes   = 16 * 1024
	maxForwardOutputTokens  = 600
	maxForwardTimeout       = 60 * time.Second
)

// Only the policy and budget worker may hold WorkerToken. The operator
// selects an approved Endpoint and provides the separate ProviderAPIKey.
type forwardConfig struct {
	Endpoint       string
	Model          string
	WorkerToken    string
	ProviderAPIKey string
	RootCAs        *x509.CertPool
	Timeout        time.Duration
}

type forwardHandler struct {
	endpoint     string
	model        string
	workerDigest [sha256.Size]byte
	providerKey  string
	client       *http.Client
}

type forwardMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

type forwardOption struct {
	Type string `json:"type"`
}

type forwardRequest struct {
	Model          string           `json:"model"`
	Messages       []forwardMessage `json:"messages"`
	Temperature    *float64         `json:"temperature"`
	MaxTokens      int              `json:"max_tokens"`
	ResponseFormat forwardOption    `json:"response_format"`
	Thinking       forwardOption    `json:"thinking"`
}

func newForwardHandler(config forwardConfig) (*forwardHandler, error) {
	endpoint, err := url.Parse(config.Endpoint)
	if err != nil || endpoint.Scheme != "https" || endpoint.Opaque != "" ||
		endpoint.Hostname() == "" || endpoint.Path == "" || endpoint.RawPath != "" ||
		endpoint.User != nil || strings.ContainsAny(config.Endpoint, "?#") {
		return nil, errors.New("invalid_forward_endpoint")
	}
	if port := endpoint.Port(); port != "" || strings.HasSuffix(endpoint.Host, ":") {
		number, err := strconv.Atoi(port)
		if err != nil || number < 1 || number > 65535 {
			return nil, errors.New("invalid_forward_endpoint")
		}
	}
	if !validForwardToken(config.WorkerToken, 32, 256) ||
		!validForwardToken(config.ProviderAPIKey, 1, 512) ||
		config.WorkerToken == config.ProviderAPIKey ||
		!validForwardToken(config.Model, 1, 128) ||
		config.Timeout <= 0 || config.Timeout > maxForwardTimeout {
		return nil, errors.New("invalid_forward_configuration")
	}

	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS12}
	if config.RootCAs != nil {
		tlsConfig.RootCAs = config.RootCAs.Clone()
	}
	transport := &http.Transport{
		DialContext:            (&net.Dialer{Timeout: config.Timeout}).DialContext,
		TLSClientConfig:        tlsConfig,
		TLSHandshakeTimeout:    config.Timeout,
		ResponseHeaderTimeout:  config.Timeout,
		IdleConnTimeout:        30 * time.Second,
		MaxResponseHeaderBytes: maxForwardHeaderBytes,
		DisableCompression:     true,
	}
	return &forwardHandler{
		endpoint:     endpoint.String(),
		model:        config.Model,
		workerDigest: sha256.Sum256([]byte(config.WorkerToken)),
		providerKey:  config.ProviderAPIKey,
		client: &http.Client{
			Transport: transport,
			Timeout:   config.Timeout,
			CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}, nil
}

// The outer service must restrict this handler to the worker-only route and
// bound inbound header and body read time with http.Server timeouts.
func (h *forwardHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	authorization := r.Header.Values("Authorization")
	if len(authorization) != 1 || !h.authorized(authorization[0]) {
		http.Error(w, "worker_not_authorized", http.StatusUnauthorized)
		return
	}
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		http.Error(w, "method_not_allowed", http.StatusMethodNotAllowed)
		return
	}
	if r.URL.RawQuery != "" || r.URL.ForceQuery || !forwardJSONContent(r.Header) {
		http.Error(w, "invalid_forward_request", http.StatusBadRequest)
		return
	}
	if r.ContentLength > maxForwardRequestBytes {
		http.Error(w, "forward_request_limit", http.StatusRequestEntityTooLarge)
		return
	}
	body := http.MaxBytesReader(w, r.Body, maxForwardRequestBytes)
	defer body.Close()
	data, err := io.ReadAll(body)
	if err != nil {
		var limit *http.MaxBytesError
		if errors.As(err, &limit) {
			http.Error(w, "forward_request_limit", http.StatusRequestEntityTooLarge)
		} else {
			http.Error(w, "invalid_forward_request", http.StatusBadRequest)
		}
		return
	}
	input, ok := decodeForwardRequest(data, h.model)
	if !ok {
		http.Error(w, "invalid_forward_request", http.StatusBadRequest)
		return
	}

	// Build a fresh provider request from the validated schema and operator
	// configuration. The worker's credential and headers stay on this hop.
	payload, err := json.Marshal(input)
	if err != nil {
		http.Error(w, "invalid_forward_request", http.StatusBadRequest)
		return
	}
	if len(payload) > maxForwardRequestBytes {
		http.Error(w, "forward_request_limit", http.StatusRequestEntityTooLarge)
		return
	}
	upstream, err := http.NewRequestWithContext(r.Context(), http.MethodPost, h.endpoint, bytes.NewReader(payload))
	if err != nil {
		http.Error(w, "forward_configuration_unavailable", http.StatusBadGateway)
		return
	}
	upstream.GetBody = nil
	upstream.Header.Set("Authorization", "Bearer "+h.providerKey)
	upstream.Header.Set("Content-Type", "application/json")
	response, err := h.client.Do(upstream)
	if err != nil {
		writeForwardTransportError(w, err)
		return
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK || !forwardJSONContent(response.Header) {
		http.Error(w, "forward_upstream_rejected", http.StatusBadGateway)
		return
	}
	result, err := io.ReadAll(io.LimitReader(response.Body, maxForwardResponseBytes+1))
	if err != nil {
		writeForwardTransportError(w, err)
		return
	}
	if len(result) > maxForwardResponseBytes || !forwardJSONObject(result) {
		http.Error(w, "invalid_forward_response", http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write(result)
}

func (h *forwardHandler) authorized(header string) bool {
	scheme, token, ok := strings.Cut(header, " ")
	digest := sha256.Sum256([]byte(token))
	return ok && strings.EqualFold(scheme, "Bearer") &&
		subtle.ConstantTimeCompare(h.workerDigest[:], digest[:]) == 1
}

func validForwardToken(value string, min, max int) bool {
	if len(value) < min || len(value) > max {
		return false
	}
	for _, char := range value {
		if char < '!' || char > '~' {
			return false
		}
	}
	return true
}

func decodeForwardRequest(data []byte, model string) (forwardRequest, bool) {
	var input forwardRequest
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if !utf8.Valid(data) || decoder.Decode(&input) != nil {
		return input, false
	}
	var extra any
	if !errors.Is(decoder.Decode(&extra), io.EOF) || input.Model != model ||
		input.Temperature == nil || *input.Temperature != 0 ||
		input.MaxTokens < 1 || input.MaxTokens > maxForwardOutputTokens ||
		input.ResponseFormat.Type != "json_object" || input.Thinking.Type != "disabled" ||
		len(input.Messages) != 2 {
		return input, false
	}
	return input, input.Messages[0].Role == "system" && strings.TrimSpace(input.Messages[0].Content) != "" &&
		input.Messages[1].Role == "user" && forwardJSONObject([]byte(input.Messages[1].Content))
}

func forwardJSONContent(header http.Header) bool {
	values := header.Values("Content-Type")
	if len(values) != 1 || len(header.Values("Content-Encoding")) != 0 {
		return false
	}
	mediaType, _, err := mime.ParseMediaType(values[0])
	return err == nil && mediaType == "application/json"
}

func forwardJSONObject(data []byte) bool {
	var object map[string]json.RawMessage
	return utf8.Valid(data) && json.Unmarshal(data, &object) == nil && object != nil
}

func writeForwardTransportError(w http.ResponseWriter, err error) {
	var networkError net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &networkError) && networkError.Timeout()) {
		http.Error(w, "forward_upstream_timeout", http.StatusGatewayTimeout)
		return
	}
	http.Error(w, "forward_upstream_unavailable", http.StatusBadGateway)
}
