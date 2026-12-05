package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const testToken = "fixture-token-with-32-or-more-characters"

func request(handler http.Handler, method, path, token, body string) (int, string) {
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, req)
	return recorder.Code, recorder.Body.String()
}

func TestGatewayRoutesAreScopedAndDoNotForward(t *testing.T) {
	var events []string
	g, err := newGateway("case-a", testToken, grants{true, true}, 100, []string{"approved-model"}, 2,
		func(route, outcome, reason string) { events = append(events, route+" "+outcome+" "+reason) })
	if err != nil {
		t.Fatal(err)
	}
	handler := g.handler()
	checks := []struct {
		name   string
		path   string
		token  string
		json   string
		status int
		reason string
	}{
		{"auth", "/v1/cases/case-a/ingest/check", "", `{}`, 401, "authentication_required"},
		{"invalid auth", "/v1/cases/case-a/ingest/check", "not-the-token", `{}`, 401, "authentication_required"},
		{"cross case", "/v1/cases/case-b/ingest/check", testToken, `{}`, 403, "case_or_action_not_authorized"},
		{"eligible", "/v1/cases/case-a/ingest/check", testToken, `{"file_type":"xlsx","size_bytes":50}`, 200, "local_preflight_required"},
		{"invalid type", "/v1/cases/case-a/ingest/check", testToken, `{"file_type":"other","size_bytes":50}`, 415, "unsupported_document_type"},
		{"file too large", "/v1/cases/case-a/ingest/check", testToken, `{"file_type":"pdf","size_bytes":101}`, 413, "file_size_limit"},
		{"model", "/v1/cases/case-a/model/check", testToken, `{"provider":"approved-model","purpose":"review"}`, 200, "outbound_disabled"},
		{"provider denied", "/v1/cases/case-a/model/check", testToken, `{"provider":"unapproved","purpose":"review"}`, 403, "provider_not_authorized"},
		{"purpose denied", "/v1/cases/case-a/model/check", testToken, `{"provider":"approved-model","purpose":"unapproved"}`, 403, "purpose_not_authorized"},
		{"text denied", "/v1/cases/case-a/model/check", testToken, `{"provider":"approved-model","purpose":"review","text":"local-only fixture"}`, 400, "invalid_request"},
		{"query denied", "/v1/cases/case-a/ingest/check?input=local-only", testToken, `{}`, 400, "unsupported_request_fields"},
		{"body too large", "/v1/cases/case-a/ingest/check", testToken, strings.Repeat(" ", maxRequestBytes+1), 413, "body_size_limit"},
	}
	for _, check := range checks {
		t.Run(check.name, func(t *testing.T) {
			status, body := request(handler, http.MethodPost, check.path, check.token, check.json)
			var result decision
			if err := json.Unmarshal([]byte(body), &result); err != nil {
				t.Fatal(err)
			}
			if status != check.status || result.Reason != check.reason || result.Forwarded {
				t.Fatalf("received HTTP %d, decision %+v", status, result)
			}
		})
	}
	all := strings.Join(events, "\n")
	for _, secret := range []string{testToken, "local-only", "case-a", "case-b"} {
		if strings.Contains(all, secret) {
			t.Fatal("audit event included request data")
		}
	}
}

func TestGatewayEnforcesStreamingBodyAndConcurrencyLimits(t *testing.T) {
	g, err := newGateway("case-a", testToken, grants{registerFile: true}, 100, nil, 1, nil)
	if err != nil {
		t.Fatal(err)
	}
	handler := g.handler()
	path := "/v1/cases/case-a/ingest/check"
	req := httptest.NewRequest(http.MethodPost, path, strings.NewReader(strings.Repeat(" ", maxRequestBytes+1)))
	req.ContentLength = -1
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+testToken)
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, req)
	if recorder.Code != http.StatusRequestEntityTooLarge {
		t.Fatalf("oversized streaming body returned HTTP %d", recorder.Code)
	}

	g.workers <- struct{}{}
	defer func() { <-g.workers }()
	status, _ := request(handler, http.MethodPost, path, testToken, `{"file_type":"pdf","size_bytes":1}`)
	if status != http.StatusTooManyRequests {
		t.Fatalf("saturated gateway returned HTTP %d", status)
	}
}

func TestGatewayDefaultModelScopeIsClosed(t *testing.T) {
	g, err := newGateway("case-a", testToken, grants{registerFile: true}, 100, nil, 1, nil)
	if err != nil {
		t.Fatal(err)
	}
	handler := g.handler()
	status, _ := request(handler, http.MethodPost, "/v1/cases/case-a/model/check", testToken, `{}`)
	if status != http.StatusForbidden {
		t.Fatalf("ungranted action returned HTTP %d", status)
	}
	status, _ = request(handler, http.MethodGet, "/healthz", "", "")
	if status != http.StatusOK {
		t.Fatalf("health returned HTTP %d", status)
	}
}
