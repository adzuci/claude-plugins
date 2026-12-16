import json, subprocess, sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analyze.py"

def run(tmp_path, files):
    proj = tmp_path / "demo"; proj.mkdir()
    for name, data in files.items():
        (proj / f"{name}.json").write_text(json.dumps(data))
    out = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path), "--json"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)

def checks(res):
    return {(f["check"], f["resource"]) for f in res["findings"]}

def test_tier1_sql_gaps(tmp_path):
    res = run(tmp_path, {"sql_instances": [{"name": "db", "region": "us-central1", "settings": {
        "availabilityType": "ZONAL", "backupConfiguration": {"enabled": True}, "userLabels": {"dr-tier": "1"}}}]})
    c = checks(res)
    for chk in ("RPO_GAP", "RTO_GAP", "NO_CROSS_REGION"):
        assert (chk, "demo/sql/db") in c

def test_sql_backups_disabled_is_critical_for_tier0(tmp_path):
    res = run(tmp_path, {"sql_instances": [{"name": "db", "settings": {"backupConfiguration": {"enabled": False}, "userLabels": {"dr-tier": "0"}}}]})
    assert any(f["check"] == "NO_BACKUP" and f["severity"] == "Critical" for f in res["findings"])

def test_unlocked_backup_bucket_and_untiered(tmp_path):
    res = run(tmp_path, {"gcs_buckets": [{"name": "app-backups", "location": "US-CENTRAL1", "location_type": "region"}]})
    c = checks(res)
    assert ("BACKUP_NOT_IMMUTABLE", "gs://app-backups") in c
    assert ("UNTIERED", "demo/app-backups") in c

def test_vault_with_enforced_retention_is_clean(tmp_path):
    res = run(tmp_path, {"backupdr_vaults": [{"name": "projects/demo/locations/us-east1/backupVaults/v",
                                             "backupMinimumEnforcedRetentionDuration": "2592000s"}]})
    assert not any(f["check"] == "BACKUP_NOT_IMMUTABLE" for f in res["findings"])
