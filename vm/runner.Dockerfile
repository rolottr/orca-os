FROM ubuntu@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-yaml git curl ca-certificates openssh-client netcat-openbsd gpgv ubuntu-cloudimage-keyring \
    qemu-system-x86=1:10.2.1+ds-1ubuntu3.4 qemu-system-arm=1:10.2.1+ds-1ubuntu3.4 \
    qemu-utils=1:10.2.1+ds-1ubuntu3.4 ovmf=2025.11-3ubuntu7.4 qemu-efi-aarch64=2025.11-3ubuntu7.4 \
    xorriso squashfs-tools shellcheck && \
    qemu-system-x86_64 -machine help | grep q35 && qemu-system-aarch64 -machine help | grep virt && \
    qemu-system-x86_64 -machine none -netdev help | grep -qx user && \
    qemu-system-aarch64 -machine none -netdev help | grep -qx user && \
    dpkg-query -W >/usr/share/orcaos-tools.tsv && rm -rf /var/lib/apt/lists/*
RUN install -d -m 700 -o 1000 -g 1000 /work
WORKDIR /src
USER 1000:1000
ENV HOME=/runbox PYTHONDONTWRITEBYTECODE=1 ORCAOS_HOME=/runbox
