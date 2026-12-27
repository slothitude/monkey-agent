# Monkey engine — static musl build, tiny runtime.
# Build from the repo root:  docker build -t monkey .
#
# The engine speaks line-delimited JSON on stdio (same protocol as the GUI
# uses), so a container needs no display: drive it with `docker run -i`.
#
# Inside Docker the network is available — plain `cargo build` (no --offline).

# ---------------------------------------------------------------- build
FROM rust:1-alpine AS build
RUN apk add --no-cache musl-dev
WORKDIR /src
COPY minion-rs/ .
# --locked when the lockfile made it into the context; plain build otherwise.
RUN cargo build --release && cp target/release/minion-rs /out-minion-rs

# ---------------------------------------------------------------- runtime
FROM alpine:3.21
RUN apk add --no-cache ca-certificates bash curl git \
    && adduser -D -u 1000 monkey
COPY --from=build /out-minion-rs /usr/local/bin/minion-rs

# Sessions, memory graph and providers.json all live under MINION_HOME.
# Mount a volume there to persist state across runs.
ENV MINION_HOME=/data \
    HOME=/data
WORKDIR /work
USER monkey

# Mount your project at /work and state at /data.
VOLUME ["/data", "/work"]
ENTRYPOINT ["/usr/local/bin/minion-rs"]
