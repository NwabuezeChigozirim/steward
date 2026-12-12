# @tool     jadx-headless-mcp 0.8.0
# @purpose  The headless JADX engine REA's Android provider drives (pinned by REA's release metadata)
# @tool     apktool 3.0.3
# @purpose  Decodes APK resources and manifests for REA's Apktool workflows
# @command  apktool
RUN mkdir -p /opt/jadx /opt/apktool \
 && curl -fsSL -o /opt/jadx/jadx-headless-mcp-0.8.0-all.jar \
      https://github.com/1013503897/jadx-headless-mcp/releases/download/v0.8.0/jadx-headless-mcp-0.8.0-all.jar \
 && echo "4b9a01c23845c123c217840182d2b5f2c26a7ca20dec3d08810b310fc80a2372  /opt/jadx/jadx-headless-mcp-0.8.0-all.jar" \
      | sha256sum -c - \
 && curl -fsSL -o /opt/apktool/apktool_3.0.3.jar \
      https://github.com/iBotPeaches/Apktool/releases/download/v3.0.3/apktool_3.0.3.jar \
 && echo "dbf930b076c6b9be08d57c449cacefc3bdd6b71ebd59b3066fc0e1f5b14f9423  /opt/apktool/apktool_3.0.3.jar" \
      | sha256sum -c - \
 && printf '#!/bin/sh\nexec java -jar /opt/apktool/apktool_3.0.3.jar "$@"\n' > /usr/local/bin/apktool \
 && chmod 755 /usr/local/bin/apktool
ENV REA_JADX_MCP_JAR=/opt/jadx/jadx-headless-mcp-0.8.0-all.jar \
    REA_APKTOOL_COMMAND=/usr/local/bin/apktool
