# @tool     jdk 25 (Eclipse Temurin on Ubuntu 24.04)
# @purpose  Base of the shared toolbox: a full JDK for Java tools, plus ps, Python, Git and archive tools
FROM eclipse-temurin:25-jdk-noble@sha256:e1a6ad3d4280bd8c0e501c240b51c85534caf2322a2ae9156fc64ed263f3892f
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates curl file git procps python3 unzip xz-utils \
 && rm -rf /var/lib/apt/lists/*
