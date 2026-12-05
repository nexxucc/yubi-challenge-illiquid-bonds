# Two-stage build: pinned bases, vendored crates, no network needed after the base pull.
# No BuildKit-only syntax on purpose: this must also build with the legacy builder.
ARG RUST_IMAGE=rust:1.100.1-slim-bookworm@sha256:e7e97f5b70b6b2ddad4aa07a235d2cf56863618ea254483aebf9e93fbac6f3bc
ARG RUNTIME_IMAGE=gcr.io/distroless/cc-debian12@sha256:e5d81ddde149641e2a9ba55be4545bc125c67de07508b03ba4c22e6eb0ded5aa

# ctx: sort the build context into dependency inputs (/deps) and runtime files (/rt).
# Optional paths (vendor, .cargo, build.rs, artifacts, data/sample) may be absent.
FROM ${RUST_IMAGE} AS ctx
COPY . /ctx
WORKDIR /ctx
RUN mkdir -p /deps /rt/data /rt/artifacts /rt/out \
 && cp Cargo.toml Cargo.lock /deps/ \
 && if [ -f build.rs ]; then cp build.rs /deps/; fi \
 && for d in .cargo vendor; do if [ -d "$d" ]; then cp -r "$d" /deps/; fi; done \
 && if [ -d artifacts ]; then cp -r artifacts/. /rt/artifacts/; fi \
 && if [ -d data/sample ]; then cp -r data/sample/. /rt/data/; fi

FROM ${RUST_IMAGE} AS build
WORKDIR /app
# RUSTC_WRAPPER is blanked so a host-side sccache setting can never leak in.
# On x86-64: x86-64-v2 and a statically linked binary; other architectures build with defaults.
ENV CARGO_INCREMENTAL=0 \
    CARGO_NET_OFFLINE=true \
    RUSTC_WRAPPER= \
    CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS="-C target-cpu=x86-64-v2 -C target-feature=+crt-static"
# Dependency layer: stub targets, so source edits do not recompile dependencies.
# The real sources overwrite src/main.rs below; a leftover empty src/lib.rs is harmless.
COPY --from=ctx /deps/ ./
# Targets declared in Cargo.toml must exist for the manifest to parse, so stub those too.
RUN mkdir -p src benches examples tests \
 && echo 'fn main() {}' > src/main.rs \
 && : > src/lib.rs \
 && for kind in bench:benches example:examples test:tests; do \
      for n in $(sed -n "/^\[\[${kind%:*}\]\]/,/^name/s/^name *= *\"\(.*\)\"/\1/p" Cargo.toml); do echo 'fn main() {}' > "${kind#*:}/$n.rs"; done; \
    done \
 && cargo build --release --locked --offline
COPY src ./src
# COPY keeps host mtimes, which can be older than the stub build: touch, or cargo ships the stub.
RUN find src -name '*.rs' -exec touch {} + \
 && cargo build --release --locked --offline --bin engine \
 && cp target/release/engine /engine

FROM ${RUNTIME_IMAGE}
COPY --from=build /engine /engine
COPY --from=ctx /rt/ /
WORKDIR /
ENTRYPOINT ["/engine"]
CMD ["run", "--in", "/data", "--out", "/out"]
