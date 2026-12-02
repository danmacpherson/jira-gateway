package main

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/fullsend-ai/jira-gateway/internal/config"
	"github.com/fullsend-ai/jira-gateway/internal/testissuer"
)

const (
	testAudience = "fullsend-jira-gateway-dev"
	testCloudID  = "11111111-2222-3333-4444-555555555555"
)

// startupConfig is a config for run with credential files in dir, the
// given issuer and upstream, and extra appended to the JSON object.
func startupConfig(t *testing.T, dir, issuer, upstreamURL, extra string) *config.Config {
	t.Helper()
	cfg, err := config.Parse(fmt.Appendf(nil, `{
	  "issuer": %q, "audience": %q,
	  "upstream_base_url": %q, "token_url": %q,
	  "read_client_id_file": %q, "read_client_secret_file": %q,
	  "write_client_id_file": %q, "write_client_secret_file": %q,
	  "listen": "127.0.0.1:0"%s}`, issuer, testAudience, upstreamURL, upstreamURL+"/oauth/token",
		filepath.Join(dir, "rid"), filepath.Join(dir, "rsec"), filepath.Join(dir, "wid"), filepath.Join(dir, "wsec"), extra))
	if err != nil {
		t.Fatal(err)
	}
	return cfg
}

func credentialDir(t *testing.T, skip string) string {
	t.Helper()
	dir := t.TempDir()
	for _, name := range []string{"rid", "rsec", "wid", "wsec"} {
		if name == skip {
			continue
		}
		if err := os.WriteFile(filepath.Join(dir, name), []byte("example-"+name), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

const staticGrants = `, "grants": [{"repository":"example-org/example-repo","repository_id":"100",
	  "repository_owner_id":"900","cloudId":"` + testCloudID + `","level":"read","projects":["ABC"]}]`

// failingUpstream answers every call with 500 and counts them.
func failingUpstream(t *testing.T) (*httptest.Server, *atomic.Int32) {
	t.Helper()
	n := new(atomic.Int32)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		n.Add(1)
		w.WriteHeader(http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)
	return srv, n
}

func wantStartupError(t *testing.T, err error, want string) {
	t.Helper()
	if err == nil {
		t.Fatalf("run started; want an error containing %q", want)
	}
	if !strings.Contains(err.Error(), want) {
		t.Fatalf("run error %q, want it to contain %q", err, want)
	}
}

// TestRunFailsClosedOnMissingCredentialFile: a missing client credential
// file stops startup before any network call.
func TestRunFailsClosedOnMissingCredentialFile(t *testing.T) {
	up, calls := failingUpstream(t)
	for _, skip := range []string{"rid", "rsec", "wid", "wsec"} {
		cfg := startupConfig(t, credentialDir(t, skip), up.URL, up.URL, staticGrants)
		wantStartupError(t, run(cfg), "is missing or empty")
	}
	if calls.Load() != 0 {
		t.Fatalf("%d network calls before the credential check failed", calls.Load())
	}
}

// TestRunFailsClosedOnDiscoveryFailure: an issuer whose OIDC discovery
// fails stops startup.
func TestRunFailsClosedOnDiscoveryFailure(t *testing.T) {
	up, _ := failingUpstream(t)
	down := httptest.NewServer(http.NotFoundHandler())
	down.Close()
	for name, issuer := range map[string]string{"unreachable": down.URL, "discovery 500": up.URL} {
		t.Run(name, func(t *testing.T) {
			cfg := startupConfig(t, credentialDir(t, ""), issuer, up.URL, staticGrants)
			wantStartupError(t, run(cfg), "oidc discovery")
		})
	}
}

// TestRunFailsClosedOnFirstGrantsFetch: with dynamic grants, a failing
// first fetch stops startup rather than serving an empty table.
func TestRunFailsClosedOnFirstGrantsFetch(t *testing.T) {
	iss := testissuer.New(t)
	up, calls := failingUpstream(t)
	extra := `, "cloud_id": "` + testCloudID + `", "grants_property_key": "example.gateway.grant", "grants": []`
	cfg := startupConfig(t, credentialDir(t, ""), iss.URL, up.URL, extra)
	wantStartupError(t, run(cfg), "grants fetch from cloud "+testCloudID)
	if calls.Load() == 0 {
		t.Fatal("the grants fetch made no upstream call")
	}
}
