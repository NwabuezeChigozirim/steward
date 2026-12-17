# The phone link: Tailscale and Google's adb in one container, so nothing else on the server can reach the phone.
FROM tailscale/tailscale:v1.106.6@sha256:b6f00ab1c0a8423591e587847c58ac21f64c043fc644a161a7f85791dbd94f45 AS tailscale

FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
ADD --checksum=sha256:214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1 \
    https://dl.google.com/android/repository/platform-tools_r37.0.3-linux.zip /tmp/platform-tools.zip
RUN python3 -m zipfile -e /tmp/platform-tools.zip /opt \
 && chmod 755 /opt/platform-tools/adb \
 && ln -s /opt/platform-tools/adb /usr/local/bin/adb \
 && rm /tmp/platform-tools.zip
COPY --from=tailscale /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
COPY start.sh scan.py /opt/link/
# adb finds the phone by address only: network discovery would also pick up strangers' devices.
ENV ADB_MDNS_AUTO_CONNECT=0 TS_NO_LOGS_NO_SUPPORT=true
CMD ["bash", "/opt/link/start.sh"]
