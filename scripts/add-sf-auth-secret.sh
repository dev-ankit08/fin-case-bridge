#!/bin/bash
# Run this yourself, in your own terminal (it handles a Salesforce login token; Claude does not).
# It reads the Salesforce CLI login for an org and stores it as SF_AUTH_URL inside the existing AWS secret fin-case-bridge/env,
# keeping the other keys. Nothing is printed.
# Usage: scripts/add-sf-auth-secret.sh [sf-org-alias]    (default: devhub)
set -euo pipefail
ORG="${1:-devhub}"
PROFILE="${AWS_PROFILE:?set AWS_PROFILE}"
REGION="${AWS_REGION:?set AWS_REGION}"
SECRET="fin-case-bridge/env"

# Newer Salesforce CLI versions print "[REDACTED]" for the auth URL unless this is set (the value stays inside this script, never printed).
export SF_TEMP_SHOW_SECRETS=true
AUTH_URL="$(sf org display --verbose --target-org "$ORG" --json | python3 -c 'import sys,json;print(json.load(sys.stdin)["result"].get("sfdxAuthUrl",""))')"
[ -n "$AUTH_URL" ] || { echo "No sfdxAuthUrl for $ORG (log in with: sf org login web --alias $ORG)"; exit 1; }
# A real URL looks like force://<client>:<secret>:<refresh token>@<host> and is well over 100 characters.
# Anything else (for example a "[REDACTED]" placeholder from a terminal that hides secrets) must not be stored.
case "$AUTH_URL" in force://*@*) ;; *) echo "The value read for $ORG is not a real sfdxAuthUrl (it starts with: ${AUTH_URL:0:10}). Run this in the macOS Terminal app, not inside a tool that hides secrets."; exit 1;; esac
[ "${#AUTH_URL}" -gt 100 ] || { echo "The value read for $ORG is too short (${#AUTH_URL} characters) to be a real sfdxAuthUrl. Run this in the macOS Terminal app."; exit 1; }

CUR="$(aws secretsmanager get-secret-value --profile "$PROFILE" --region "$REGION" --secret-id "$SECRET" --query SecretString --output text)"
NEW="$(CUR="$CUR" AUTH_URL="$AUTH_URL" python3 -c 'import os,json;d=json.loads(os.environ["CUR"]);d["SF_AUTH_URL"]=os.environ["AUTH_URL"];print(json.dumps(d))')"
aws secretsmanager put-secret-value --profile "$PROFILE" --region "$REGION" --secret-id "$SECRET" --secret-string "$NEW" >/dev/null
echo "Stored SF_AUTH_URL in $SECRET (org: $ORG). Now tell Claude to redeploy."
