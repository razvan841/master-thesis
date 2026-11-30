# One image for the four testbed containers, the build container and the simulator (sim_runner.py).
# The code is not copied in: the repository is mounted at /thesis (docker-compose.yml).
FROM ubuntu:24.04

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential cmake pkg-config libssl-dev git ca-certificates \
        iproute2 ethtool tcpdump iputils-ping procps sudo \
        python3 python3-yaml \
    && rm -rf /var/lib/apt/lists/*

# The mounted repository belongs to another user; let git read it (runner.py records the commit).
RUN git config --system --add safe.directory '*'

WORKDIR /tmp
