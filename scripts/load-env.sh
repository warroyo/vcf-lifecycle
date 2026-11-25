#!/usr/bin/env bash
# Usage: source scripts/load-env.sh   (exports every variable in .env)
set -a
. "$(dirname "${BASH_SOURCE[0]:-$0}")/../.env"
set +a
