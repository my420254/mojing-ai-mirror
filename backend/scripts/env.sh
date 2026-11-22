# Sourced by the scripts: loads .env from the module root into the environment.
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi
