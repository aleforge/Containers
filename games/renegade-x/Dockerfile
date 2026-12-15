# Renegade X dedicated server — AleForge Wine runtime + TA patcher installer.
# Builds:
#   ghcr.io/aleforge/games:renegade-x            (runtime, non-root)
#   ghcr.io/aleforge/games:renegade-x-installer  (Wings install only, root)
#
# Same pattern as other AleForge eggs: install runs in a root installer image;
# the customer runtime container stays USER container / Wings system user.
# syntax=docker/dockerfile:1.7

FROM ghcr.io/aleforge/wine:10 AS base

LABEL author="AleForge" maintainer="info@aleforge.net"
LABEL org.opencontainers.image.title="Renegade X"
LABEL org.opencontainers.image.description="Wine runtime and explicit TA patcher installer for Renegade X multiplayer servers."
LABEL org.opencontainers.image.source="https://github.com/aleforge/containers"
LABEL org.opencontainers.image.licenses=MIT

ARG RENX_IMAGE_VERSION=0.1.8

USER root
RUN mkdir -p /opt/renegade-x /home/container \
    && if ! id -u container >/dev/null 2>&1; then \
         useradd -m -d /home/container -s /bin/bash container; \
       fi \
    && chown container:container /home/container

COPY scripts/ /opt/renegade-x/
COPY sources.lock.json LICENSE THIRD_PARTY.md /opt/renegade-x/
RUN chmod 755 /opt/renegade-x/entrypoint.sh \
    && chmod 644 /opt/renegade-x/*.py /opt/renegade-x/sources.lock.json \
                 /opt/renegade-x/LICENSE /opt/renegade-x/THIRD_PARTY.md

# Disable the generic wine yolk SteamCMD auto-update; Renegade X updates only on reinstall.
ENV HOME=/home/container \
    USER=container \
    WINEARCH=win64 \
    WINEPREFIX=/home/container/.wine \
    WINEDEBUG=-all \
    WINEDLLOVERRIDES="mshtml=" \
    TZ=UTC \
    AUTO_UPDATE=0 \
    LANG=en_US.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    RENX_IMAGE_VERSION=${RENX_IMAGE_VERSION}

WORKDIR /home/container
EXPOSE 7777/udp 27015/udp
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/opt/renegade-x/entrypoint.sh"]
CMD ["start"]

# Wings install: must be root so /mnt/install/install.sh is readable (mode 0700).
FROM base AS installer
USER root

# Customer runtime: never root.
FROM base AS runtime
USER container
