#!/usr/bin/env bash
# Read-only GCP inventory of backup / DR posture. Never mutates resources.
set -uo pipefail
PROJECTS=""; OUT="./bcpdr-out"
while getopts "p:o:" o; do case $o in p) PROJECTS="$OPTARG";; o) OUT="$OPTARG";; *) echo "usage: $0 [-p 'proj1 proj2'] [-o outdir]"; exit 1;; esac; done
command -v gcloud >/dev/null || { echo "gcloud required"; exit 1; }
mkdir -p "$OUT"; LOG="$OUT/errors.log"; : > "$LOG"
[ -z "$PROJECTS" ] && PROJECTS=$(gcloud projects list --format="value(projectId)" 2>>"$LOG")

run() { # run <project> <name> <command...>
  local p=$1 n=$2; shift 2
  if ! "$@" --format=json > "$OUT/$p/$n.json" 2>>"$LOG"; then
    echo "[$p] $n failed (API disabled or no permission)" >> "$LOG"; echo "[]" > "$OUT/$p/$n.json"; fi
}

for P in $PROJECTS; do
  echo ">> $P"; mkdir -p "$OUT/$P"
  G="gcloud --project=$P --quiet"
  run $P compute_disks            $G compute disks list
  run $P compute_instances        $G compute instances list
  run $P compute_snapshots        $G compute snapshots list
  run $P compute_resource_policies $G compute resource-policies list
  run $P compute_machine_images   $G compute machine-images list
  run $P backupdr_vaults          $G backup-dr backup-vaults list --location=-
  run $P backupdr_plans           $G backup-dr backup-plans list --location=-
  run $P backupdr_associations    $G backup-dr backup-plan-associations list --location=-
  run $P backupdr_mgmt_servers    $G backup-dr management-servers list --location=-
  run $P sql_instances            $G sql instances list
  run $P alloydb_clusters         $G alloydb clusters list --region=-
  run $P alloydb_backups          $G alloydb backups list --region=-
  run $P spanner_instances        $G spanner instances list
  for I in $(jq -r '.[].name|split("/")|last' "$OUT/$P/spanner_instances.json" 2>/dev/null); do
    run $P "spanner_backups_$I"   $G spanner backups list --instance="$I"
    run $P "spanner_dbs_$I"       $G spanner databases list --instance="$I"
  done
  run $P firestore_databases      $G firestore databases list
  run $P firestore_backup_schedules_default $G firestore backups schedules list --database="(default)"
  run $P firestore_backups        $G firestore backups list
  run $P bigtable_instances       $G bigtable instances list
  run $P bigtable_clusters        $G bigtable clusters list
  run $P gcs_buckets              $G storage buckets list
  run $P gke_clusters             $G container clusters list
  run $P gke_backup_plans         $G container backup-restore backup-plans list --location=-
  run $P filestore_instances      $G filestore instances list
  run $P filestore_backups        $G filestore backups list --region=-
  run $P redis_instances          $G redis instances list --region=-
  run $P kms_keyrings_global      $G kms keyrings list --location=global
  run $P dns_zones                $G dns managed-zones list
  run $P secrets                  $G secrets list
  if command -v bq >/dev/null; then
    bq --project_id="$P" ls --format=json > "$OUT/$P/bq_datasets.json" 2>>"$LOG" || echo "[]" > "$OUT/$P/bq_datasets.json"
    for D in $(jq -r '.[].datasetReference.datasetId' "$OUT/$P/bq_datasets.json" 2>/dev/null); do
      bq --project_id="$P" show --format=json "$P:$D" > "$OUT/$P/bq_ds_$D.json" 2>>"$LOG" || true
    done
  fi
done
echo "Done. Output: $OUT  (see $LOG for skipped collectors)"
