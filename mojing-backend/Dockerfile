FROM golang:1.24-alpine AS builder

WORKDIR /src
RUN apk add --no-cache ca-certificates git

COPY go.mod go.sum ./
RUN go mod download

COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/mojing-server ./cmd/mojing-server \
    && CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/mojing-worker ./cmd/mojing-worker

FROM alpine:3.20

RUN apk add --no-cache ca-certificates tzdata wget \
    && adduser -D -H -s /sbin/nologin appuser

WORKDIR /app
COPY --from=builder /out/mojing-server /app/mojing-server
COPY --from=builder /out/mojing-worker /app/mojing-worker
COPY config ./config
RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8011

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD wget -qO- http://127.0.0.1:8011/health || exit 1

ENTRYPOINT ["/app/mojing-server"]
