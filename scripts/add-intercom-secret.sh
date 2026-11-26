#!/bin/bash
# Run this yourself in the macOS Terminal app (it handles an Intercom token; Claude does not).
# It copies INTERCOM_ACCESS_TOKEN and INTERCOM_ADMIN_ID from the first bridge's .env into the AWS secret fin-case-bridge/env,
# keeping the other keys. Nothing is printed.
# Usage: scripts/add-intercom-secret.sh [path-to-env-file]
set -euo pipefail
ENVFILE="${1:-}"
if [ -z "$ENVFILE" ]; then
  ENVFILE="$(ls -d "$HOME"/Library/Application\ Support/Claude/local-agent-mode-sessions/*/*/*/outputs/fin-meshmesh-poc/.env 2>/dev/null | head -1)"
fi
[ -f "$ENVFILE" ] || { echo "Could not find the first bridge's .env. Pass its path as the first argument."; exit 1; }
PROFILE="${AWS_PROFILE:?set AWS_PROFILE}"; REGION="${AWS_REGION:?set AWS_REGION}"; SECRET="fin-case-bridge/env"

TOKEN="$(grep -E '^INTERCOM_ACCESS_TOKEN=' "$ENVFILE" | head -1 | cut -d= -f2- | tr -d '\r')"
ADMIN="$(grep -E '^INTERCOM_ADMIN_ID=' "$ENVFILE" | head -1 | cut -d= -f2- | tr -d '\r')"
[ -n "$TOKEN" ] && [ -n "$ADMIN" ] || { echo "INTERCOM_ACCESS_TOKEN or INTERCOM_ADMIN_ID is empty in $ENVFILE"; exit 1; }
case "$TOKEN" in *REDACTED*) echo "The token in $ENVFILE is a placeholder, not a real token."; exit 1;; esac
[ "${#TOKEN}" -gt 20 ] || { echo "The token looks too short (${#TOKEN} characters) to be real."; exit 1; }

CUR="$(aws secretsmanager get-secret-value --profile "$PROFILE" --region "$REGION" --secret-id "$SECRET" --query SecretString --output text)"
NEW="$(CUR="$CUR" T="$TOKEN" A="$ADMIN" python3 -c 'import os,json;d=json.loads(os.environ["CUR"]);d["INTERCOM_ACCESS_TOKEN"]=os.environ["T"];d["INTERCOM_ADMIN_ID"]=os.environ["A"];print(json.dumps(d))')"
aws secretsmanager put-secret-value --profile "$PROFILE" --region "$REGION" --secret-id "$SECRET" --secret-string "$NEW" >/dev/null
echo "Stored INTERCOM_ACCESS_TOKEN and INTERCOM_ADMIN_ID in $SECRET. Now tell Claude to redeploy."
