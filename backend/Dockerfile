FROM debian:bookworm-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    g++ \
    cmake \
    make \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY CMakeLists.txt KVStore.h KVStore.cpp main.cpp ./
RUN cmake -S . -B build && cmake --build build -j

FROM debian:bookworm-slim AS runtime

WORKDIR /app
COPY --from=builder /src/engine /app/engine

EXPOSE 8080
CMD ["/app/engine"]
