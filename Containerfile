# Reference Jira gateway: static Go binary on distroless, non-root.
# Base images are pinned by index digest (multi-arch); refresh both together.
FROM --platform=$BUILDPLATFORM docker.io/library/golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY cmd ./cmd
COPY internal ./internal
# No defaults: buildx and podman set these from --platform, and a default
# would override that value and build the wrong architecture.
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath -ldflags="-s -w" -o /out/jira-gateway ./cmd/jira-gateway

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /out/jira-gateway /jira-gateway
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/jira-gateway"]
CMD ["-config", "/etc/jira-gateway/config/config.json"]
