"""Sync Flagsmith features according to Section 13 of SRS v2.2.

Ensures the 2 canonical demo flags exist in Flagsmith:
- new-checkout-auto (Flag A — auto-Panic)
- new-checkout-manual (Flag B — manual Panic then Kill)

Deletes leftover test artifacts from Flagsmith.
Cleans up local SQLite flags and rollouts to match.
"""

from datetime import datetime, timezone
from controller.flagsmith_client import flagsmith_client
from controller.database import get_db, get_immediate_db

def sync():
    p, e = flagsmith_client.get_project_and_env()
    client = flagsmith_client._get_client()

    # 1. Ensure the 2 canonical demo flags exist in Flagsmith
    canonical_flags = ["new-checkout-auto", "new-checkout-manual"]
    for flag_name in canonical_flags:
        flagsmith_client.create_feature_if_missing(flag_name, default_enabled=False)
        flagsmith_client.snapshot_baseline(flag_name)
        print(f"Ensured flag '{flag_name}' exists in Flagsmith.")

    # 2. Delete test artifacts from Flagsmith
    r = client.get(f"{flagsmith_client.api_url}/api/v1/projects/{p}/features/", headers=flagsmith_client.admin_headers)
    for f in r.json().get("results", []):
        fname = f["name"]
        fid = f["id"]
        if fname not in canonical_flags:
            del_r = client.delete(f"{flagsmith_client.api_url}/api/v1/projects/{p}/features/{fid}/", headers=flagsmith_client.admin_headers)
            print(f"Deleted test feature '{fname}' (id {fid}): {del_r.status_code}")

    # 3. List current Flagsmith features
    r2 = client.get(f"{flagsmith_client.api_url}/api/v1/projects/{p}/features/", headers=flagsmith_client.admin_headers)
    final_features = [f["name"] for f in r2.json().get("results", [])]
    print(f"Active Flagsmith features: {final_features}")

    # 4. Clean local SQLite database to match
    now = datetime.now(timezone.utc).isoformat()
    with get_immediate_db() as conn:
        # Delete test flags from local database
        for f in conn.execute("SELECT id, name FROM flags").fetchall():
            if f["name"] not in canonical_flags:
                conn.execute("DELETE FROM requests WHERE flag_id = ?", (f["id"],))
                conn.execute("DELETE FROM rollouts WHERE flag_id = ?", (f["id"],))
                conn.execute("DELETE FROM flags WHERE id = ?", (f["id"],))
                print(f"Removed test flag '{f['name']}' from local SQLite database.")

        # Ensure canonical flags are inserted into local flags table
        for fname in canonical_flags:
            conn.execute(
                "INSERT OR IGNORE INTO flags (name, default_value, environment_id, created_at) VALUES (?, 'False', ?, ?)",
                (fname, flagsmith_client.env_key, now)
            )

    print("Flagsmith synchronization complete.")

if __name__ == "__main__":
    sync()

