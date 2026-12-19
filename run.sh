#!/usr/bin/env bash
set -euo pipefail

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PROFILE="daily_life"
if [[ $# -ge 1 ]]; then
  case "$1" in
    daily_life|office)
      PROFILE="$1"
      shift
      ;;
    --*)
      # First arg is already a flag; keep default profile
      ;;
    *)
      echo "[ERROR] Profil tidak dikenal: '$1'. Gunakan 'daily_life' atau 'office'." >&2
      echo "Contoh: ./run.sh office   atau   ./run.sh daily_life --mock-llm" >&2
      exit 1
      ;;
  esac
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 tidak ditemukan." >&2
  if [[ -n "${TERMUX_VERSION:-}" ]] || [[ "${PREFIX:-}" == *"/com.termux/"* ]]; then
    echo "Install di Termux: pkg update && pkg install -y python" >&2
  fi
  exit 1
fi

ENV_LABEL="Linux/macOS"
if [[ -n "${TERMUX_VERSION:-}" ]] || [[ "${PREFIX:-}" == *"/com.termux/"* ]]; then
  ENV_LABEL="Android Termux"
  case "$SCRIPT_DIR" in
    /storage/*|/sdcard/*)
      echo "[INFO] Folder berada di storage/SD card (mungkin noexec). Binary akan disalin otomatis ke \$PREFIX/tmp/offline_ai_bin/."
      ;;
  esac
fi

echo "========================================================"
echo "  Portable Offline AI Agent ($ENV_LABEL)"
echo "  Mode aktif  : $PROFILE"
echo "  Buka browser: http://127.0.0.1:3000"
echo "========================================================"

exec python3 "$SCRIPT_DIR/app.py" --profile "$PROFILE" "$@"
