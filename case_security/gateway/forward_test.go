package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const (
	forwardWorkerToken  = "synthetic-forward-worker-token-for-tests"
	forwardProviderKey  = "synthetic-forward-provider-key"
	forwardProviderPath = "/approved/chat/completions"
	forwardTestModel    = "fixture-model"
	forwardTestRequest  = `{"model":"fixture-model","messages":[{"role":"system","content":"Check the synthetic record."},{"role":"user","content":"{\"contact\":\"[EMAIL]\"}"}],"temperature":0,"max_tokens":600,"response_format":{"type":"json_object"},"thinking":{"type":"disabled"}}`
	forwardTestResponse = `{"choices":[{"message":{"content":"{}"},"finish_reason":"stop"}]}`
)

func testForwardConfig(endpoint string) forwardConfig {
	return forwardConfig{
		Endpoint:       endpoint,
		Model:          forwardTestModel,
		WorkerToken:    forwardWorkerToken,
		ProviderAPIKey: forwardProviderKey,
		Timeout:        2 * time.Second,
	}
}

func TestForwardRequiresOperatorConfiguration(t *testing.T) {
	const base = "https://127.0.0.1:1"
	for _, endpoint := range []string{
		"",
		"http://127.0.0.1/approved",
		base,
		base + "/approved?",
		base + "/approved#",
		"https://fixture-user@127.0.0.1/approved",
		"https://127.0.0.1:0/approved",
		"https://127.0.0.1:65536/approved",
	} {
		if _, err := newForwardHandler(testForwardConfig(endpoint)); err == nil {
			t.Errorf("invalid endpoint accepted: %q", endpoint)
		}
	}
	for _, modify := range []func(*forwardConfig){
		func(c *forwardConfig) { c.WorkerToken = "" },
		func(c *forwardConfig) { c.ProviderAPIKey = c.WorkerToken },
		func(c *forwardConfig) { c.ProviderAPIKey = "fixture\nvalue" },
		func(c *forwardConfig) { c.Model = "" },
		func(c *forwardConfig) { c.Timeout = maxForwardTimeout + time.Second },
	} {
		config := testForwardConfig(base + forwardProviderPath)
		modify(&config)
		if _, err := newForwardHandler(config); err == nil {
			t.Error("invalid forwarding configuration accepted")
		}
	}
}

type unreadForwardBody struct {
	t *testing.T
}

func (b unreadForwardBody) Read([]byte) (int, error) {
	b.t.Fatal("forward handler read a body before authenticating the worker")
	return 0, io.EOF
}

func (unreadForwardBody) Close() error { return nil }

func TestForwardAuthenticatesBeforeReadingBody(t *testing.T) {
	handler, err := newForwardHandler(testForwardConfig("https://127.0.0.1:1" + forwardProviderPath))
	if err != nil {
		t.Fatal(err)
	}
	for _, auth := range [][]string{
		nil,
		{"Bearer different-worker"},
		{"Bearer " + forwardProviderKey},
		{"Bearer " + forwardWorkerToken, "Bearer different-worker"},
	} {
		req := httptest.NewRequest(http.MethodPost, "/fixture", unreadForwardBody{t})
		req.Header["Authorization"] = auth
		recorder := httptest.NewRecorder()
		handler.ServeHTTP(recorder, req)
		if recorder.Code != http.StatusUnauthorized {
			t.Fatalf("unexpected unauthorized status %d", recorder.Code)
		}
	}
}

func newForwardTestUpstream(handler http.Handler, maxTLS uint16) *httptest.Server {
	server := httptest.NewUnstartedServer(handler)
	server.Config.ErrorLog = log.New(io.Discard, "", 0)
	server.TLS = &tls.Config{MaxVersion: maxTLS}
	server.StartTLS()
	return server
}

func testForwardHandler(t *testing.T, upstream *httptest.Server, trust bool, timeout time.Duration) *forwardHandler {
	t.Helper()
	config := testForwardConfig(upstream.URL + forwardProviderPath)
	config.RootCAs = x509.NewCertPool()
	if trust {
		config.RootCAs.AddCert(upstream.Certificate())
	}
	config.Timeout = timeout
	handler, err := newForwardHandler(config)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(handler.client.CloseIdleConnections)
	return handler
}

func forwardTestCall(handler *forwardHandler, path string, body io.Reader) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, path, body)
	req.Header.Set("Authorization", "Bearer "+forwardWorkerToken)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Fixture-Header", "worker-metadata")
	req.Header.Set("Idempotency-Key", "synthetic")
	req.Header.Set("Cookie", "fixture-cookie")
	output := httptest.NewRecorder()
	handler.ServeHTTP(output, req)
	return output
}

func TestForwardUsesOperatorEndpointAndCredential(t *testing.T) {
	var receipts atomic.Int32
	upstream := newForwardTestUpstream(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		receipts.Add(1)
		data, err := io.ReadAll(r.Body)
		if err != nil || string(data) != forwardTestRequest || r.URL.Path != forwardProviderPath ||
			r.Method != http.MethodPost || r.TLS == nil {
			t.Error("upstream received an unexpected request")
		}
		if r.Header.Get("Authorization") != "Bearer "+forwardProviderKey ||
			r.Header.Get("X-Fixture-Header") != "" || r.Header.Get("Idempotency-Key") != "" ||
			r.Header.Get("Cookie") != "" {
			t.Error("upstream authorization or header isolation failed")
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Set-Cookie", "upstream-fixture-cookie")
		_, _ = w.Write([]byte(forwardTestResponse))
	}), 0)
	defer upstream.Close()

	handler := testForwardHandler(t, upstream, true, 2*time.Second)
	transport := handler.client.Transport.(*http.Transport)
	if transport.Proxy != nil || transport.TLSClientConfig.InsecureSkipVerify {
		t.Fatal("unexpected proxy or TLS verification override")
	}
	response := forwardTestCall(handler, "/internal/model", strings.NewReader(forwardTestRequest))
	if response.Code != http.StatusOK || response.Body.String() != forwardTestResponse || receipts.Load() != 1 ||
		response.Header().Get("Set-Cookie") != "" || response.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("unexpected forwarded response: status=%d, receipts=%d", response.Code, receipts.Load())
	}
}

func TestForwardRejectsInvalidRequestsBeforeUpstream(t *testing.T) {
	var receipts atomic.Int32
	upstream := newForwardTestUpstream(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		receipts.Add(1)
	}), 0)
	defer upstream.Close()
	handler := testForwardHandler(t, upstream, true, 2*time.Second)

	for _, body := range []string{
		`{"model":"fixture-model"}`,
		strings.Replace(forwardTestRequest, forwardTestModel, "other-model", 1),
		strings.Replace(forwardTestRequest, `"max_tokens":600`, `"max_tokens":601`, 1),
		strings.Replace(forwardTestRequest, `"role":"system"`, `"role":"assistant"`, 1),
		strings.Replace(forwardTestRequest, `{\"contact\":\"[EMAIL]\"}`, `plain fixture text`, 1),
		strings.Replace(forwardTestRequest, `"type":"disabled"`, `"type":"enabled"`, 1),
		strings.TrimSuffix(forwardTestRequest, "}") + `,"stream":true}`,
		forwardTestRequest + ` {}`,
	} {
		out := forwardTestCall(handler, "/internal/model", strings.NewReader(body))
		if out.Code != http.StatusBadRequest {
			t.Fatalf("invalid request status %d", out.Code)
		}
	}
	if out := forwardTestCall(handler, "/internal/model?case=fixture", strings.NewReader(forwardTestRequest)); out.Code != http.StatusBadRequest {
		t.Fatalf("query string status %d", out.Code)
	}
	oversized := bytes.NewBufferString(strings.Repeat(" ", maxForwardRequestBytes+1))
	if out := forwardTestCall(handler, "/internal/model", oversized); out.Code != http.StatusRequestEntityTooLarge {
		t.Fatalf("oversized request status %d", out.Code)
	}
	if out := forwardTestCall(handler, "/internal/model", io.LimitReader(strings.NewReader(strings.Repeat(" ", maxForwardRequestBytes+1)), maxForwardRequestBytes+1)); out.Code != http.StatusRequestEntityTooLarge {
		t.Fatalf("oversized streaming request status %d", out.Code)
	}
	expandsDuringEncoding := strings.Replace(forwardTestRequest, "[EMAIL]", strings.Repeat("<", maxForwardRequestBytes/4), 1)
	if out := forwardTestCall(handler, "/internal/model", strings.NewReader(expandsDuringEncoding)); out.Code != http.StatusRequestEntityTooLarge {
		t.Fatalf("oversized encoded upstream request status %d", out.Code)
	}
	if receipts.Load() != 0 {
		t.Fatal("invalid request reached upstream")
	}
}

func TestForwardBoundsTLSAndUpstreamResponse(t *testing.T) {
	for _, check := range []struct {
		name    string
		status  int
		reason  string
		receipt int32
	}{
		{"untrusted_certificate", 502, "forward_upstream_unavailable", 0},
		{"below_tls_minimum", 502, "forward_upstream_unavailable", 0},
		{"redirect", 502, "forward_upstream_rejected", 1},
		{"provider_error", 502, "forward_upstream_rejected", 1},
		{"response_limit", 502, "invalid_forward_response", 1},
		{"invalid_response", 502, "invalid_forward_response", 1},
		{"header_timeout", 504, "forward_upstream_timeout", 1},
		{"body_timeout", 504, "forward_upstream_timeout", 1},
	} {
		t.Run(check.name, func(t *testing.T) {
			var receipts, redirectHits atomic.Int32
			handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/redirect-target" {
					redirectHits.Add(1)
					w.WriteHeader(http.StatusNoContent)
					return
				}
				receipts.Add(1)
				// Read the body first so request cancellation can close the handler context.
				_, _ = io.Copy(io.Discard, r.Body)
				w.Header().Set("Content-Type", "application/json")
				switch check.name {
				case "redirect":
					w.Header().Set("Location", "/redirect-target")
					w.WriteHeader(http.StatusTemporaryRedirect)
				case "provider_error":
					w.WriteHeader(http.StatusInternalServerError)
					_, _ = w.Write([]byte(`{"private":"provider-fixture-detail"}`))
				case "response_limit":
					_, _ = w.Write([]byte(`{"data":"` + strings.Repeat("x", maxForwardResponseBytes) + `"}`))
				case "invalid_response":
					_, _ = w.Write([]byte(`{"private":"provider-fixture-detail"`))
				case "header_timeout":
					waitForForwardCancellation(r.Context())
				case "body_timeout":
					w.WriteHeader(http.StatusOK)
					w.(http.Flusher).Flush()
					waitForForwardCancellation(r.Context())
				}
			})
			timeout, maxTLS := 2*time.Second, uint16(0)
			if strings.HasSuffix(check.name, "_timeout") {
				timeout = 250 * time.Millisecond
			}
			if check.name == "below_tls_minimum" {
				maxTLS = tls.VersionTLS11
			}
			upstream := newForwardTestUpstream(handler, maxTLS)
			defer upstream.Close()
			forwarder := testForwardHandler(t, upstream, check.name != "untrusted_certificate", timeout)
			output := forwardTestCall(forwarder, "/internal/model", strings.NewReader(forwardTestRequest))
			if output.Code != check.status || output.Body.String() != check.reason+"\n" ||
				receipts.Load() != check.receipt || redirectHits.Load() != 0 {
				t.Fatalf("status=%d, receipts=%d, redirect receipts=%d", output.Code, receipts.Load(), redirectHits.Load())
			}
		})
	}
}

func waitForForwardCancellation(ctx context.Context) {
	select {
	case <-ctx.Done():
	case <-time.After(2 * time.Second):
	}
}
