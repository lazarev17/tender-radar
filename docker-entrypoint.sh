#!/bin/sh
set -e

# The real bidding profile is a secret, not a build artifact — it never enters
# the image. Supply it as PROFILE_YAML and it is written at boot.
if [ -n "$PROFILE_YAML" ]; then
  printf '%s' "$PROFILE_YAML" > /app/config/company_profile.yaml
elif [ ! -f /app/config/company_profile.yaml ]; then
  echo "No bidding profile. Set the PROFILE_YAML secret to the contents of your" >&2
  echo "config/company_profile.yaml, then redeploy." >&2
  exit 1
fi

if [ -z "$WEB_USER" ] || [ -z "$WEB_PASSWORD" ]; then
  echo "WEB_USER and WEB_PASSWORD must be set. The dashboard exposes your bid" >&2
  echo "pipeline and will not start without authentication." >&2
  exit 1
fi

mkdir -p "$(dirname "${TENDER_RADAR_DB:-/data/tender_radar.db}")" "${TENDER_RADAR_OUT:-/data/bids}"
exec "$@"
