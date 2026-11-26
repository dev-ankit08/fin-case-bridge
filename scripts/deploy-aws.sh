#!/bin/bash
# Deploy the current working tree to the EC2 instance (code only; data/ is kept) and re-read the settings from Secrets Manager.
# Needs: the aws CLI logged in, the S3 bucket and the instance created by the hosting setup (docs, section 14.2).
# Usage: DEPLOY_BUCKET=<bucket> INSTANCE_ID=<i-...> AWS_PROFILE=<profile> AWS_REGION=<region> scripts/deploy-aws.sh
set -euo pipefail
PROFILE="${AWS_PROFILE:?set AWS_PROFILE}"; REGION="${AWS_REGION:?set AWS_REGION}"
BUCKET="${DEPLOY_BUCKET:?set DEPLOY_BUCKET}"
INSTANCE="${INSTANCE_ID:?set INSTANCE_ID}"
cd "$(dirname "$0")/.."
TGZ="$(mktemp -t fincasebridge).tgz"
tar czf "$TGZ" --exclude .git --exclude data --exclude .env --exclude __pycache__ --exclude tests --exclude '*.tgz' .
aws s3 cp "$TGZ" "s3://$BUCKET/fin-case-bridge.tgz" --profile "$PROFILE" --region "$REGION" --only-show-errors
rm -f "$TGZ"
CMDS='["set -e","cd /opt/fin-case-bridge","aws s3 cp s3://'"$BUCKET"'/fin-case-bridge.tgz /tmp/app.tgz --region '"$REGION"' --only-show-errors","tar xzf /tmp/app.tgz -C /opt/fin-case-bridge","SECRET=$(aws secretsmanager get-secret-value --secret-id fin-case-bridge/env --region '"$REGION"' --query SecretString --output text)","python3 -c \"import json,sys;d=json.loads(sys.argv[1]);print(chr(10).join(k+chr(61)+v for k,v in d.items()))\" \"$SECRET\" > .env","chown -R casebridge:casebridge /opt/fin-case-bridge","if [ -f deploy.env ]; then cat deploy.env >> .env; fi","chmod 600 .env","systemctl restart fin-case-bridge","sleep 3","curl -s -m 5 http://127.0.0.1:8788/health"]'
CID="$(aws ssm send-command --profile "$PROFILE" --region "$REGION" --instance-ids "$INSTANCE" --document-name AWS-RunShellScript --parameters "commands=$CMDS" --query Command.CommandId --output text)"
sleep 14
aws ssm get-command-invocation --profile "$PROFILE" --region "$REGION" --command-id "$CID" --instance-id "$INSTANCE" --query '[Status,StandardOutputContent,StandardErrorContent]' --output text
