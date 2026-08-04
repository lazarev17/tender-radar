#!/bin/sh
set -e

# The real bidding profile is a secret, not a build artifact — it never enters
# the image. Supply it at boot, base64 preferred: a multi-line YAML value gets
# mangled by most platform CLIs and secret stores, a single base64 line does not.
if [ -n "$PROFILE_YAML_B64" ]; then
  printf '%s' "$PROFILE_YAML_B64" | base64 -d > /app/config/company_profile.yaml \
    || { echo "PROFILE_YAML_B64 is not valid base64." >&2; exit 1; }
elif [ -n "$PROFILE_YAML" ]; then
  printf '%s' "$PROFILE_YAML" > /app/config/company_profile.yaml
elif [ ! -f /app/config/company_profile.yaml ]; then
  echo "No bidding profile." >&2
  echo "Set PROFILE_YAML_B64 to the base64 of config/company_profile.yaml:" >&2
  echo "  base64 -i config/company_profile.yaml | tr -d '\\n'" >&2
  exit 1
fi

# Fail loudly here rather than 500ing on the first request.
python -c "import sys; sys.path.insert(0,'/app'); from tender_radar.config import profile; profile()" \
  || { echo "The bidding profile is present but will not parse. Check it is the" >&2
       echo "complete file and that base64 encoding did not truncate it." >&2; exit 1; }

if [ -z "$WEB_USER" ] || [ -z "$WEB_PASSWORD" ]; then
  echo "WEB_USER and WEB_PASSWORD must be set. The dashboard exposes your bid" >&2
  echo "pipeline and will not start without authentication." >&2
  exit 1
fi

mkdir -p "$(dirname "${TENDER_RADAR_DB:-/data/tender_radar.db}")" "${TENDER_RADAR_OUT:-/data/bids}"
exec "$@"
