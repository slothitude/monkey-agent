# LEGION Core — multi-stage container build.
#
# NOTE: the production binary is normally cross-compiled on the host; this
# in-container build exists for CI/portability. The project is dependency-free
# EXCEPT serde / serde_json / anyhow / chrono, so `cargo build --release
# --offline` is impossible in-container (no vendored crates) — this stage
# NEEDS network access to crates.io for those four crates.
#
# The NATS bus is EXTERNAL (nats://137.23.15.204:8784) — it is NOT part of
# this image; the container must be able to reach it over the network.
FROM rust:1-bookworm AS build
WORKDIR /src
# ui/ + assets/ are embedded at compile time (include_str!/include_bytes!);
# build.rs is a no-op on non-Windows targets, so the icon embedding stays green.
COPY Cargo.toml Cargo.lock build.rs ./
COPY src ./src
COPY ui ./ui
COPY assets ./assets
RUN cargo build --release

FROM debian:bookworm-slim AS runtime
COPY --from=build /src/target/release/legion-core /usr/local/bin/legion-core
# Admin token: override at run time (-e LEGION_TOKEN=...) or mount a token
# file and pass --nats-token/--token-file flags via a custom command.
ENV LEGION_TOKEN=monkey-army
# Bus: supply -e LEGION_BUS_URL / -e LEGION_BUS_TOKEN at run time. No bus
# vars → the container serves bus-less on the mailspool alone.
ENV LEGION_BUS_URL=""
ENV LEGION_BUS_TOKEN=""
# All node state (harnesses, members, mail, knowledge) lives here — mount a
# volume or the collective gets amnesia on restart.
VOLUME /data
EXPOSE 8601
ENTRYPOINT ["/bin/sh", "-c", "exec /usr/local/bin/legion-core --listen-all --port 8601 --data /data ${LEGION_BUS_URL:+--nats $LEGION_BUS_URL} ${LEGION_BUS_TOKEN:+--nats-token $LEGION_BUS_TOKEN}"]
