FROM ubuntu@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
ENV DEBIAN_FRONTEND=noninteractive
# The live archive deletes older package builds once updates replace them.
# Install every runner package at a pinned version from a dated Ubuntu
# snapshot. APT still checks the archive signatures. The base has no CA bundle
# for HTTPS to snapshot.ubuntu.com, so extract Mozilla root CAs from the signed
# live ca-certificates archive into /tmp without installing live packages into
# the image, then install ca-certificates itself from the snapshot.
RUN snapshot=https://snapshot.ubuntu.com/ubuntu/20261228T205536Z/ && \
    apt-get update && \
    mkdir -m 777 /tmp/ca && \
    (cd /tmp/ca && apt-get download ca-certificates && \
     dpkg-deb -x ca-certificates_*.deb /tmp/ca/root && \
     cat /tmp/ca/root/usr/share/ca-certificates/mozilla/*.crt > /tmp/ca.crt) && \
    sed -i -E "s#^URIs: http://(archive|security)[.]ubuntu[.]com/ubuntu/?\$#URIs: $snapshot#" \
        /etc/apt/sources.list.d/ubuntu.sources && \
    test "$(grep -c '^URIs: ' /etc/apt/sources.list.d/ubuntu.sources)" = \
         "$(grep -cxF "URIs: $snapshot" /etc/apt/sources.list.d/ubuntu.sources)" && \
    rm -rf /var/lib/apt/lists/* && \
    apt-get -o Acquire::Check-Valid-Until=false -o Acquire::https::CaInfo=/tmp/ca.crt \
        -o Acquire::Retries=5 -o Acquire::Queue-Mode=access update && \
    apt-get -o Acquire::Check-Valid-Until=false -o Acquire::https::CaInfo=/tmp/ca.crt \
        -o Acquire::Retries=5 -o Acquire::Queue-Mode=access install -y --no-install-recommends \
        python3=3.14.3-0ubuntu2 \
        python3-yaml=6.0.3-1build1 \
        git=1:2.53.0-1ubuntu1.2 \
        curl=8.18.0-1ubuntu2.9 \
        ca-certificates=20261130ubuntu0.26.04.1 \
        openssh-client=1:10.2p1-2ubuntu3.8 \
        netcat-openbsd=1.234-1 \
        gpgv=2.4.8-4ubuntu3.2 \
        ubuntu-cloudimage-keyring=2023.11.28.1build1 \
        qemu-system-x86=1:10.2.1+ds-1ubuntu3.4 \
        qemu-system-arm=1:10.2.1+ds-1ubuntu3.4 \
        qemu-utils=1:10.2.1+ds-1ubuntu3.4 \
        ovmf=2025.11-3ubuntu7.4 \
        qemu-efi-aarch64=2025.11-3ubuntu7.4 \
        xorriso=1:1.5.6-1.1ubuntu4 \
        squashfs-tools=1:4.7.5-1 \
        shellcheck=0.11.0-2 && \
    rm -rf /tmp/ca /tmp/ca.crt /var/lib/apt/lists/* && \
    qemu-system-x86_64 -machine help | grep q35 && qemu-system-aarch64 -machine help | grep virt && \
    qemu-system-x86_64 -machine none -netdev help | grep -qx user && \
    qemu-system-aarch64 -machine none -netdev help | grep -qx user && \
    dpkg-query -W >/usr/share/orcaos-tools.tsv
RUN install -d -m 700 -o 1000 -g 1000 /work
WORKDIR /src
USER 1000:1000
ENV HOME=/runbox PYTHONDONTWRITEBYTECODE=1 ORCAOS_HOME=/runbox
