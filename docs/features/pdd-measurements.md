# Feature: Pdd-Measurements

## Scenario: gh subprocess receives proxy and CA environment variables

**Given** `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`, `SSL_CERT_DIR`, and `CURL_CA_BUNDLE` are set in the host environment and GitHub is reachable only through the configured proxy
**When** `pdd-measurements` runs and invokes `_gh_env()` to construct the subprocess environment
**Then** the `gh api` call succeeds and the step exits as `pdd-measurements:complete`

## Scenario: metrics record step falls back to submodule script

**Given** `AI_AGILE_ROOT` is set to a consuming repository root that has no `scripts/append-metrics-record.sh`
**When** `pdd-measurements` calls `_append_metrics_record()`
**Then** the step resolves `append-metrics-record.sh` to the submodule copy and writes the metrics record without error
