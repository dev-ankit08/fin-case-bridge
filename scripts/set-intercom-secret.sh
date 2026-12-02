#!/bin/bash
# Run this yourself in the macOS Terminal app (it handles an Intercom token; Claude does not).
# Copy the Intercom access token of the target workspace to the clipboard first, then run:
#   AWS_PROFILE=emark AWS_REGION=us-east-2 scripts/set-intercom-secret.sh <expected-app-id>
# It checks the token with Intercom's /me (the token must belong to that workspace), then stores
# INTERCOM_ACCESS_TOKEN and INTERCOM_ADMIN_ID (the token owner's admin id) in the AWS secret
# fin-case-bridge/env, keeping the other keys. The token is never printed.
set -euo pipefail
APP="${1:?pass the workspace app id, for example w8eqbjo3}"
PROFILE="${AWS_PROFILE:?set AWS_PROFILE}"; REGION="${AWS_REGION:?set AWS_REGION}"; SECRET="fin-case-bridge/env"

TOKEN="$(pbpaste | tr -d '\r\n ')"
[ "${#TOKEN}" -gt 20 ] || { echo "The clipboard does not hold a token (${#TOKEN} characters)."; exit 1; }

ME="$(curl -sS -H "Authorization: Bearer $TOKEN" -H "Accept: application/json" https://api.intercom.io/me)"
read -r ADMIN TOKAPP <<<"$(ME="$ME" python3 -c 'import os,json;d=json.loads(os.environ["ME"]);print(d.get("id",""),(d.get("app") or {}).get("id_code",""))')"
[ -n "$ADMIN" ] || { echo "Intercom did not accept the token. Its answer:"; ME="$ME" python3 -c 'import os,json
try: d=json.loads(os.environ["ME"]); print("  ", "; ".join(e.get("code","")+": "+e.get("message","") for e in d.get("errors",[])) or d)
except Exception: print("   (not JSON)", os.environ["ME"][:200])'; exit 1; }
[ "$TOKAPP" = "$APP" ] || { echo "This token belongs to workspace '$TOKAPP', not '$APP'. Nothing stored."; exit 1; }

CUR="$(aws secretsmanager get-secret-value --profile "$PROFILE" --region "$REGION" --secret-id "$SECRET" --query SecretString --output text)"
NEW="$(CUR="$CUR" T="$TOKEN" A="$ADMIN" python3 -c 'import os,json;d=json.loads(os.environ["CUR"]);d["INTERCOM_ACCESS_TOKEN"]=os.environ["T"];d["INTERCOM_ADMIN_ID"]=os.environ["A"];print(json.dumps(d))')"
aws secretsmanager put-secret-value --profile "$PROFILE" --region "$REGION" --secret-id "$SECRET" --secret-string "$NEW" >/dev/null
ADMINS="$(curl -sS -H "Authorization: Bearer $TOKEN" -H "Accept: application/json" https://api.intercom.io/admins)"
echo "Bot admins in $APP (use the Fin one as INTERCOM_SENDER_ADMIN_ID in deploy.env):"
ADMINS="$ADMINS" python3 -c 'import os,json;[print("  ",a.get("id"),a.get("name"),a.get("type")) for a in json.loads(os.environ["ADMINS"]).get("admins",[]) if "fin" in (a.get("name") or "").lower() or a.get("type")=="bot"]'
printf '' | pbcopy
echo "Stored the $APP token (owner admin id $ADMIN) in $SECRET and cleared the clipboard. Now tell Claude to redeploy."
