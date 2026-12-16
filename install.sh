#!/bin/sh
# Puts Steward on a new Ubuntu or Debian server and starts its setup. Run it from a copy of this repository:
#
#   apt-get update && apt-get install -y git
#   git clone <this repository's address> /opt/steward
#   /opt/steward/install.sh
#
# It installs Python when it is missing, makes the steward command work in every terminal, and hands over to
# steward bootstrap, with any options you give. Running it again is safe.
set -eu

home=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this as root: sudo $home/install.sh" >&2
  exit 3
fi
if [ "$home" != /opt/steward ]; then
  echo "Steward belongs in /opt/steward, and this copy is in $home." >&2
  echo "Clone the repository into /opt/steward and run /opt/steward/install.sh" >&2
  exit 3
fi
if ! command -v apt-get >/dev/null 2>&1; then
  echo "Steward sets up Ubuntu and Debian servers; this one has no apt-get." >&2
  exit 3
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "Installing Python"
  apt-get -o DPkg::Lock::Timeout=900 update -q >/dev/null
  DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=900 install -y -q python3 >/dev/null
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "Steward needs Python 3.11 or later (Ubuntu 24.04 or Debian 12, or later)." >&2
  exit 3
fi
mkdir -p /usr/local/bin
if [ -e /usr/local/bin/steward ] && [ ! -L /usr/local/bin/steward ]; then
  echo "/usr/local/bin/steward is a file Steward did not put there; move it away first." >&2
  exit 3
fi
ln -sfn "$home/bin/steward" /usr/local/bin/steward
exec /usr/local/bin/steward bootstrap "$@"
