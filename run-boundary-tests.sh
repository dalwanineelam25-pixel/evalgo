#!/bin/sh
# Run the boundary tests inside the spike VM as root.
# Bytecode caching is off: the shared folder doesn't always pass file
# modification times through, so cached .pyc files can go stale.
set -e
exec orb -m evalgo-spike -u root env PYTHONDONTWRITEBYTECODE=1 sh -c \
  'cd /spike && /opt/evalgo-venv/bin/pytest -p no:cacheprovider boundary/tests "$@"' -- "$@"
