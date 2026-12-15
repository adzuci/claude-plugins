#!/usr/bin/env python3
"""Normalize gcp_inventory.sh output into a backup -> DR tier map and automated risk findings.

usage: analyze.py OUTDIR [--tiers tiers.yaml] [--json]
Emits Markdown (default) or JSON. Pure stdlib; YAML tiers need PyYAML or use a .json file.
"""
import argparse, json, os, re, sys
from pathlib import Path

TIER_TARGETS = {  # tier: (RPO minutes, RTO minutes, needs cross-region)
    "0": (0, 15, True), "1": (15, 60, True), "2": (240, 480, True),
    "3": (1440, 4320, False), "4": (10080, 20160, False),
}

def load(d, name):
    f = d / f"{name}.json"
    try:
        return json.loads(f.read_text()) if f.exists() else []
    except json.JSONDecodeError:
        return []

def region_of(loc):
    if not loc: return ""
    loc = loc.split("/")[-1].lower()
    return re.sub(r"-[a-z]$", "", loc)  # zone -> region

def load_tiers(path):
    if not path: return {}
    txt = Path(path).read_text()
    if path.endswith(".json"): return json.loads(txt)
    try:
        import yaml
        return yaml.safe_load(txt) or {}
    except ImportError:
        sys.exit("PyYAML not installed; pass tiers as .json")

def tier_for(name, labels, tiers):
    for pat, t in (tiers.get("resources") or {}).items():
        if re.fullmatch(pat.replace("*", ".*"), name): return str(t)
    labels = labels or {}
    for k in ("dr-tier", "dr_tier", "criticality", "tier"):
        if k in labels: return re.sub(r"\D", "", labels[k]) or labels[k]
    return "UNTIERED"

class Rows:
    def __init__(s): s.rows, s.findings = [], []
    def add(s, **r): s.rows.append(r)
    def risk(s, sev, check, res, detail): s.findings.append(dict(severity=sev, check=check, resource=res, detail=detail))

def analyze_project(p, d, tiers, R):
    # ---- Compute disks ----
    snaps = load(d, "compute_snapshots")
    snap_by_disk = {}
    for s in snaps:
        snap_by_disk.setdefault(s.get("sourceDisk", "").split("/")[-1], []).append(s)
    policies = {x["selfLink"]: x for x in load(d, "compute_resource_policies") if "selfLink" in x}
    for disk in load(d, "compute_disks"):
        n = disk["name"]; reg = region_of(disk.get("zone") or disk.get("region", ""))
        t = tier_for(n, disk.get("labels"), tiers)
        sched = [policies.get(rp, {}) for rp in disk.get("resourcePolicies", [])]
        sched = [x for x in sched if x.get("snapshotSchedulePolicy")]
        ds = snap_by_disk.get(n, [])
        locs = set()
        for x in sched:
            locs |= set(x["snapshotSchedulePolicy"].get("snapshotProperties", {}).get("storageLocations", []))
        locs |= {l for s in ds for l in s.get("storageLocations", [])}
        mech = []
        if sched: mech.append("snapshot schedule")
        if ds: mech.append(f"{len(ds)} snapshots")
        if disk.get("asyncPrimaryDisk") or disk.get("resourceStatus", {}).get("asyncPrimaryDisk"): mech.append("async replication")
        if "replicaZones" in disk: mech.append("regional PD")
        R.add(project=p, type="Compute Disk", name=n, region=reg, tier=t, protection=", ".join(mech) or "NONE",
              backup_locations=",".join(sorted(locs)) or "-")
        if not mech: R.risk("High" if t in ("0","1","2") else "Medium", "NO_BACKUP", f"{p}/disk/{n}", "No snapshot schedule, snapshots or replication")
        elif not sched and ds: R.risk("Medium", "MANUAL_BACKUP_ONLY", f"{p}/disk/{n}", "Snapshots exist but no schedule")
        if mech and locs and all(region_of(l) == reg for l in locs) and t in ("0","1","2"):
            R.risk("High", "SAME_REGION_BACKUP", f"{p}/disk/{n}", f"Backups only in {reg}")

    # ---- Backup and DR Service ----
    vaults = load(d, "backupdr_vaults")
    for v in vaults:
        dur = v.get("backupMinimumEnforcedRetentionDuration", "0s")
        R.add(project=p, type="Backup Vault", name=v["name"].split("/")[-1], region=v["name"].split("/")[3] if v["name"].count("/")>3 else "",
              tier="-", protection=f"enforced retention {dur}", backup_locations="-")
        if dur in ("0s", "", None): R.risk("High", "BACKUP_NOT_IMMUTABLE", v["name"], "Backup vault has no minimum enforced retention")
    assoc = load(d, "backupdr_associations")
    if not vaults and not assoc and not snaps:
        R.risk("Medium", "NO_CENTRAL_BACKUP", p, "No Backup and DR vaults/plans and no snapshots in project")

    # ---- Cloud SQL ----
    for i in load(d, "sql_instances"):
        n = i["name"]; s = i.get("settings", {}); bc = s.get("backupConfiguration", {})
        t = tier_for(n, s.get("userLabels"), tiers)
        mech = []
        if bc.get("enabled"): mech.append(f"automated backups ({bc.get('backupRetentionSettings',{}).get('retainedBackups','?')} kept)")
        if bc.get("pointInTimeRecoveryEnabled") or bc.get("binaryLogEnabled"): mech.append("PITR")
        if s.get("availabilityType") == "REGIONAL": mech.append("HA")
        if i.get("replicaNames"): mech.append(f"replicas:{len(i['replicaNames'])}")
        loc = bc.get("location", "default(multi-region)")
        R.add(project=p, type="Cloud SQL", name=n, region=i.get("region",""), tier=t, protection=", ".join(mech) or "NONE", backup_locations=loc)
        if not bc.get("enabled"): R.risk("Critical" if t in ("0","1") else "High", "NO_BACKUP", f"{p}/sql/{n}", "Automated backups disabled")
        if bc.get("enabled") and not ("PITR" in mech) and t in ("0","1","2"):
            R.risk("High", "RPO_GAP", f"{p}/sql/{n}", "No PITR; RPO limited to daily backup")
        if t in ("0","1") and s.get("availabilityType") != "REGIONAL": R.risk("High", "RTO_GAP", f"{p}/sql/{n}", "Tier 0/1 without HA")
        if t in ("0","1") and not i.get("replicaNames"): R.risk("High", "NO_CROSS_REGION", f"{p}/sql/{n}", "No cross-region replica for Tier 0/1")
        if s.get("deletionProtectionEnabled") is False: R.risk("Medium", "NO_DELETION_PROTECTION", f"{p}/sql/{n}", "Deletion protection off")

    # ---- Spanner ----
    for inst in load(d, "spanner_instances"):
        n = inst["name"].split("/")[-1]; cfg = inst.get("config","").split("/")[-1]
        bks = load(d, f"spanner_backups_{n}")
        multi = cfg.startswith(("nam","eur","asia")) or "multi" in cfg
        t = tier_for(n, inst.get("labels"), tiers)
        R.add(project=p, type="Spanner", name=n, region=cfg, tier=t,
              protection=", ".join(filter(None, ["multi-region" if multi else "", f"{len(bks)} backups" if bks else ""])) or "NONE", backup_locations="-")
        if not bks: R.risk("High", "NO_BACKUP", f"{p}/spanner/{n}", "No Spanner backups (replication is not backup)")

    # ---- Firestore ----
    for db in load(d, "firestore_databases"):
        n = db["name"].split("/")[-1]
        pitr = db.get("pointInTimeRecoveryEnablement") == "POINT_IN_TIME_RECOVERY_ENABLED"
        sch = load(d, "firestore_backup_schedules_default") if n == "(default)" else []
        R.add(project=p, type="Firestore", name=n, region=db.get("locationId",""), tier=tier_for(n, {}, tiers),
              protection=", ".join(filter(None, ["PITR" if pitr else "", "backup schedule" if sch else ""])) or "NONE", backup_locations="-")
        if not sch: R.risk("High", "NO_BACKUP", f"{p}/firestore/{n}", "No scheduled backups")
        if db.get("deleteProtectionState") != "DELETE_PROTECTION_ENABLED": R.risk("Medium", "NO_DELETION_PROTECTION", f"{p}/firestore/{n}", "Delete protection off")

    # ---- GCS ----
    for b in load(d, "gcs_buckets"):
        n = b.get("name"); lt = b.get("location_type", b.get("locationType","")).lower()
        mech = []
        if b.get("versioning_enabled") or b.get("versioning",{}).get("enabled"): mech.append("versioning")
        rp = b.get("retention_policy") or b.get("retentionPolicy")
        if rp: mech.append("retention" + (" LOCKED" if rp.get("isLocked") or rp.get("is_locked") else ""))
        sd = b.get("soft_delete_policy") or b.get("softDeletePolicy") or {}
        if sd.get("retentionDurationSeconds") not in (None, "0", 0): mech.append("soft delete")
        if lt in ("multi-region","dual-region"): mech.append(lt)
        t = tier_for(n, b.get("labels"), tiers)
        R.add(project=p, type="GCS Bucket", name=n, region=b.get("location",""), tier=t, protection=", ".join(mech) or "NONE", backup_locations=lt)
        if "backup" in (n or "").lower() and not rp: R.risk("High", "BACKUP_NOT_IMMUTABLE", f"gs://{n}", "Backup bucket without retention policy/lock")
        if t in ("0","1","2") and lt == "region": R.risk("Medium", "SAME_REGION_BACKUP", f"gs://{n}", "Single-region bucket for tiered data")

    # ---- GKE ----
    plans = load(d, "gke_backup_plans")
    planned = {pl.get("cluster","").split("/")[-1] for pl in plans}
    for c in load(d, "gke_clusters"):
        n = c["name"]; t = tier_for(n, c.get("resourceLabels"), tiers)
        R.add(project=p, type="GKE", name=n, region=c.get("location",""), tier=t,
              protection="Backup for GKE" if n in planned else "NONE", backup_locations="-")
        if n not in planned: R.risk("Medium", "NO_BACKUP", f"{p}/gke/{n}", "No Backup for GKE plan (stateful workloads/PVs unprotected; IaC may cover stateless)")

    # ---- Filestore / Redis / BigQuery ----
    fbk = {b.get("sourceInstance","").split("/")[-1] for b in load(d, "filestore_backups")}
    for f in load(d, "filestore_instances"):
        n = f["name"].split("/")[-1]
        R.add(project=p, type="Filestore", name=n, region=f["name"].split("/")[3], tier=tier_for(n, f.get("labels"), tiers),
              protection="backups" if n in fbk else "NONE", backup_locations="-")
        if n not in fbk: R.risk("High", "NO_BACKUP", f"{p}/filestore/{n}", "No Filestore backups")
    for r in load(d, "redis_instances"):
        n = r["name"].split("/")[-1]; pers = r.get("persistenceConfig",{}).get("persistenceMode","DISABLED")
        R.add(project=p, type="Memorystore", name=n, region=r.get("locationId",""), tier=tier_for(n, r.get("labels"), tiers),
              protection=f"{r.get('tier','')}, persistence {pers}", backup_locations="-")
    for f in sorted(d.glob("bq_ds_*.json")):
        try: ds = json.loads(f.read_text())
        except Exception: continue
        n = ds["datasetReference"]["datasetId"]; tt = int(ds.get("maxTimeTravelHours", 168))
        R.add(project=p, type="BigQuery", name=n, region=ds.get("location",""), tier=tier_for(n, ds.get("labels"), tiers),
              protection=f"time travel {tt}h", backup_locations="same")
        if tt < 168: R.risk("Low", "RPO_GAP", f"{p}:{n}", f"Time travel reduced to {tt}h")

    # ---- Dependencies ----
    if not load(d, "kms_keyrings_global") and (d / "kms_keyrings_global.json").exists():
        pass  # informational only

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("outdir"); ap.add_argument("--tiers"); ap.add_argument("--json", action="store_true")
    a = ap.parse_args(); root = Path(a.outdir); tiers = load_tiers(a.tiers); R = Rows()
    for d in sorted(x for x in root.iterdir() if x.is_dir()):
        analyze_project(d.name, d, tiers, R)
    for r in R.rows:
        if r["tier"] == "UNTIERED": R.risk("Medium", "UNTIERED", f"{r['project']}/{r['name']}", f"{r['type']} has no DR tier assigned")
    order = {"Critical":0,"High":1,"Medium":2,"Low":3}
    R.findings.sort(key=lambda f: order[f["severity"]])
    if a.json:
        print(json.dumps({"dr_map": R.rows, "findings": R.findings}, indent=2)); return
    print("# DR Backup Map\n\n| Project | Type | Resource | Region | Tier | Protection | Backup location |\n|---|---|---|---|---|---|---|")
    for r in R.rows:
        print(f"| {r['project']} | {r['type']} | {r['name']} | {r['region']} | {r['tier']} | {r['protection']} | {r['backup_locations']} |")
    counts = {k: sum(f['severity']==k for f in R.findings) for k in order}
    print(f"\n# Automated Findings\n\n{counts}\n\n| Severity | Check | Resource | Detail |\n|---|---|---|---|")
    for f in R.findings:
        print(f"| {f['severity']} | {f['check']} | {f['resource']} | {f['detail']} |")
    print("\n> Automated checks cover configuration only. Process, restore-testing and dependency risks require the manual checks in references/risk-checks.md.")

if __name__ == "__main__":
    main()
