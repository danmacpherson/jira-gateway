.DEFAULT_GOAL := help
.PHONY: help build test cover fuzz-smoke lint fmt vet tidy-check vuln image check pre-commit ci

# Let Go download the toolchain go.mod asks for when the local one is older.
GOTOOLCHAIN ?= auto
export GOTOOLCHAIN

BIN         := jira-gateway
IMAGE       ?= localhost/jira-gateway:local
GOLANGCI    ?= golangci-lint
GOVULNCHECK ?= govulncheck
FUZZTIME    ?= 5s
# package:FuzzTarget, one per fuzz test (grep -rn "^func Fuzz").
FUZZ_TARGETS := ./internal/jql:FuzzValidate \
                ./internal/policy:FuzzParseRequestURI \
                ./internal/respfilter:FuzzSearchFilter \
                ./internal/strictjson:FuzzParse

help:
	@echo "Targets:"
	@echo "  build       build ./$(BIN)"
	@echo "  test        Go tests with -race, then the deploy Python tests"
	@echo "  cover       coverage profile (coverage.out) and total"
	@echo "  fuzz-smoke  run each fuzz target for FUZZTIME ($(FUZZTIME))"
	@echo "  lint        golangci-lint run"
	@echo "  fmt         format Go code (gofumpt, goimports)"
	@echo "  vet         go vet"
	@echo "  tidy-check  fail if go mod tidy changes go.mod or go.sum"
	@echo "  vuln        govulncheck on the built binary"
	@echo "  image       podman build of the Containerfile as $(IMAGE)"
	@echo "  check       lint, vet, tidy-check and test"
	@echo "  pre-commit  every pre-commit hook on all files"
	@echo "  ci          what CI runs: pre-commit, test, fuzz-smoke, vuln, image"

build:
	CGO_ENABLED=0 go build -trimpath -o $(BIN) ./cmd/jira-gateway

test:
	go test -race -count=1 ./...
	python3 -m unittest discover -s deploy -p 'test_*.py'

cover:
	go test -count=1 -coverprofile=coverage.out ./...
	go tool cover -func=coverage.out | tail -1

fuzz-smoke:
	@set -e; for t in $(FUZZ_TARGETS); do \
		echo "fuzz $$t"; \
		go test -run='^$$' -fuzz="^$${t#*:}$$" -fuzztime=$(FUZZTIME) "$${t%%:*}"; \
	done

lint:
	$(GOLANGCI) run ./...

fmt:
	$(GOLANGCI) fmt ./...

vet:
	go vet ./...

tidy-check:
	go mod tidy
	git diff --exit-code -- go.mod go.sum

# Binary mode scans what the active toolchain links in, standard library
# included, so run it with the toolchain the image uses (mise.toml).
# Source mode (govulncheck ./...) fails on Go 1.27 with govulncheck v1.10.0:
# its loader rejects the generic methods in math/rand/v2 ("generic method
# requires go1.27 or later"). Switch back once a release loads Go 1.27.
vuln: build
	$(GOVULNCHECK) -mode=binary ./$(BIN)

image:
	podman build -f Containerfile -t $(IMAGE) .

check: lint vet tidy-check test

pre-commit:
	pre-commit run --all-files

ci: pre-commit test fuzz-smoke vuln image
