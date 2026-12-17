#!/usr/bin/env bash
# Read-only AWS inventory of backup / DR posture. Never mutates resources.
# usage: aws_inventory.sh [-r "us-east-1 us-west-2"] [-o outdir]   (uses current AWS profile)
set -uo pipefail
REGIONS=""; OUT="./dr-out"
while getopts "r:o:" o; do case $o in r) REGIONS="$OPTARG";; o) OUT="$OPTARG";; *) exit 1;; esac; done
command -v aws >/dev/null || { echo "aws CLI required"; exit 1; }
ACCT=$(aws sts get-caller-identity --query Account --output text) || exit 1
D="$OUT/aws-$ACCT"; mkdir -p "$D"; LOG="$OUT/errors.log"; touch "$LOG"
[ -z "$REGIONS" ] && REGIONS=$(aws ec2 describe-regions --query 'Regions[].RegionName' --output text 2>>"$LOG")
run() { local n=$1; shift; "$@" --output json > "$D/$n.json" 2>>"$LOG" || { echo "[aws-$ACCT] $n failed" >> "$LOG"; echo "{}" > "$D/$n.json"; }; }
for R in $REGIONS; do
  A="aws --region $R"
  run "rds_instances_$R"     $A rds describe-db-instances
  run "rds_clusters_$R"      $A rds describe-db-clusters
  run "ebs_volumes_$R"       $A ec2 describe-volumes
  run "ebs_snapshots_$R"     $A ec2 describe-snapshots --owner-ids self
  run "dlm_policies_$R"      $A dlm get-lifecycle-policies
  run "backup_vaults_$R"     $A backup list-backup-vaults
  run "backup_plans_$R"      $A backup list-backup-plans
  run "backup_protected_$R"  $A backup list-protected-resources
  run "dynamodb_tables_$R"   $A dynamodb list-tables
  for T in $(jq -r '.TableNames[]?' "$D/dynamodb_tables_$R.json"); do
    run "dynamodb_pitr_${R}_$T" $A dynamodb describe-continuous-backups --table-name "$T"
  done
done
run s3_buckets aws s3api list-buckets
for B in $(jq -r '.Buckets[]?.Name' "$D/s3_buckets.json"); do
  run "s3_versioning_$B" aws s3api get-bucket-versioning --bucket "$B"
  run "s3_objectlock_$B" aws s3api get-object-lock-configuration --bucket "$B"
  run "s3_replication_$B" aws s3api get-bucket-replication --bucket "$B"
  run "s3_location_$B"   aws s3api get-bucket-location --bucket "$B"
done
echo "Done. Output: $D"
