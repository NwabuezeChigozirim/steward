# @tool     ghidra 12.2 (ghidra_12.2_PUBLIC_20261016)
# @purpose  Native disassembly and decompilation; REA's Ghidra provider uses it
# @command  ghidra-headless
RUN curl -fsSL -o /tmp/ghidra.zip \
      https://github.com/NationalSecurityAgency/ghidra/releases/download/Ghidra_12.2_build/ghidra_12.2_PUBLIC_20261016.zip \
 && echo "2c2cd776db3c1f6a097ba418922378ac3649cadd5e844a6f5f088ae628a7be67  /tmp/ghidra.zip" | sha256sum -c - \
 && unzip -q /tmp/ghidra.zip -d /opt \
 && rm /tmp/ghidra.zip \
 && ln -s /opt/ghidra_12.2_PUBLIC/support/analyzeHeadless /usr/local/bin/ghidra-headless
ENV GHIDRA_INSTALL_DIR=/opt/ghidra_12.2_PUBLIC
