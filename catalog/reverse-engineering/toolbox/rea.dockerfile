# @tool     node 22.24.0
# @purpose  JavaScript runtime for REA
# @tool     rea-agents 7.1.0
# @purpose  REA (Reverse Engineer Anything): its CLI and MCP server, from npm with the package's own lockfile
# @command  rea
RUN curl -fsSL -o /tmp/node.tar.xz https://nodejs.org/dist/v22.24.0/node-v22.24.0-linux-x64.tar.xz \
 && echo "d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2  /tmp/node.tar.xz" | sha256sum -c - \
 && mkdir -p /opt/node && tar -xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 --no-same-owner \
 && rm /tmp/node.tar.xz
ENV PATH=/opt/node/bin:$PATH
RUN npm install -g --no-fund --no-audit rea-agents@7.1.0 \
 && npm cache clean --force \
 && rea --version
