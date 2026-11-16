FROM golang:1.25-alpine AS build
# OpenTelemetry Go 1.47 needs Go 1.26: the 1.25 image fetches that toolchain itself (go.mod's go line).
ENV GOTOOLCHAIN=auto
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -o /returns-helper .

FROM alpine:3.22
COPY --from=build /returns-helper /returns-helper
USER 65534:65534
ENTRYPOINT ["/returns-helper"]
