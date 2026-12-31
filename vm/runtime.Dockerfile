USER root
ARG ORCAOS_ARCH=amd64
ENV ORCAOS_ARCH=${ORCAOS_ARCH}
RUN install -d -m 700 -o 1000 -g 1000 /state
COPY --chmod=0444 launch.py qemu.py firmware.lock keys.py diskcheck.py base.qcow2 /opt/
USER 1000:1000
VOLUME ["/state"]
ENTRYPOINT ["python3", "-I", "/opt/launch.py"]
