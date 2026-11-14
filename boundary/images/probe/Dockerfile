# Stand-in for an untrusted agent in the negative tests: it has the usual
# network and scripting tools an agent (or an attacker) could use.
FROM alpine:3.22
RUN apk add --no-cache curl bind-tools python3 iputils-ping netcat-openbsd
