# Builds a self-contained AirPlay 2 bundle for the AirPlay receiver plugin:
# shairport-sync built for AirPlay 2 (pipe output, metadata pipe, mDNS handed to Music
# Assistant) and its timing companion NQPTP, with every shared library they need that is
# not part of glibc. The binaries find the bundled libraries through their RPATH, so the
# bundle runs from any folder of the Music Assistant image (Debian trixie) without
# touching the image's own libraries.
#
#   docker buildx build -f airplay2/Dockerfile --output type=local,dest=out airplay2
#   -> out/ma-airplay2/{bin,lib,VERSION}

ARG PYTHON_VERSION=3.14
FROM python:${PYTHON_VERSION}-slim-trixie AS build

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git autoconf automake libtool pkg-config ca-certificates \
        libpopt-dev libconfig-dev libssl-dev \
        libsodium-dev libplist-dev libplist-utils libgcrypt20-dev uuid-dev xxd \
        libavutil-dev libavcodec-dev libavformat-dev libswresample-dev \
        patchelf file \
    && rm -rf /var/lib/apt/lists/*

# tags are mutable: the fetched tag is checked against the pinned commit
ARG NQPTP_VERSION=1.2.9
ARG NQPTP_SHA=ab8fb67483411640fd7f1e193889482f2421c37c
ARG SHAIRPORT_VERSION=5.6.3
ARG SHAIRPORT_SHA=7ce90d89529dd760488f20592a7cbff626672f6c

RUN set -eux \
    && git init /src/nqptp && cd /src/nqptp \
    && git remote add origin https://github.com/mikebrady/nqptp.git \
    && git fetch --depth 1 origin "refs/tags/${NQPTP_VERSION}" && git checkout FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "${NQPTP_SHA}" \
    && rm -rf .git \
    && autoreconf -fi && ./configure && make -j"$(nproc)"

# remote control commands from a named pipe (AirPlay 2 remote control without MQTT/D-Bus)
COPY patches/ /patches/
RUN set -eux \
    && git init /src/shairport-sync && cd /src/shairport-sync \
    && git remote add origin https://github.com/mikebrady/shairport-sync.git \
    && git fetch --depth 1 origin "refs/tags/${SHAIRPORT_VERSION}" && git checkout FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "${SHAIRPORT_SHA}" \
    && git apply /patches/shairport-sync-remote-pipe.patch \
    # without git metadata the binary reports its release version, which the plugin checks
    && rm -rf .git \
    && autoreconf -fi \
    && ./configure \
        --with-airplay-2 \
        --with-pipe \
        --with-stdout \
        --with-metadata \
        --with-metadata-pipe \
        --with-remote-pipe \
        --without-avahi \
        --without-dns-sd \
        --with-ssl=openssl \
        --sysconfdir=/etc \
    && make -j"$(nproc)"

COPY bundle.sh /bundle.sh
RUN sh /bundle.sh /src/shairport-sync/shairport-sync /src/nqptp/nqptp /out/ma-airplay2 \
        "${SHAIRPORT_VERSION}" "${NQPTP_VERSION}"

FROM scratch AS export
COPY --from=build /out/ /
