#!/usr/bin/env bash
# Verify fixtures from locked dependencies, or include the full local evidence checks.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
case "${1:-}" in
    "") export COLLISIONS_FIXTURES_ONLY=1 ;;
    --full) export COLLISIONS_FIXTURES_ONLY=0 ;;
    *) echo "Usage: $0 [--full]" >&2; exit 2 ;;
esac

mpl_cache="$(mktemp -d)"
trap 'rmdir "$mpl_cache" 2>/dev/null || rm -rf "$mpl_cache"' EXIT
export MPLCONFIGDIR="${MPLCONFIGDIR:-$mpl_cache}"

verify() (
    cd "$repo/projects/$1"
    shift
    echo "Verifying $(basename "$PWD")"
    uv sync --locked --inexact --python 3.13 --no-install-project "$@"
    PYTHONPATH=src "${UV_PROJECT_ENVIRONMENT:-.venv}/bin/python" "$repo/scripts/run_unit_tests.py"
)

verify road_to_safety
verify trucks --extra analysis
verify bicycles
