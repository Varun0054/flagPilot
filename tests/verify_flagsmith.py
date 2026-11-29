import os
import sys
import uuid
import httpx
from dotenv import load_dotenv

load_dotenv()

API_URL = os.getenv("FLAGSMITH_API_URL_EXTERNAL", "http://127.0.0.1:8001").rstrip("/")
API_KEY = os.getenv("FLAGSMITH_API_KEY", "").strip()
ENV_KEY = os.getenv("FLAGSMITH_ENVIRONMENT_ID", "").strip()
SERVER_KEY = os.getenv("FLAGSMITH_SERVER_KEY", "").strip()

if not API_KEY or not ENV_KEY:
    print("FAIL: Missing FLAGSMITH_API_KEY or FLAGSMITH_ENVIRONMENT_ID in .env")
    sys.exit(1)

auth_header_value = API_KEY
if not (auth_header_value.startswith("Token ") or auth_header_value.startswith("Api-Key ") or auth_header_value.startswith("Bearer ")):
    if auth_header_value.startswith("api."):
        auth_header_value = f"Api-Key {auth_header_value}"
    else:
        auth_header_value = f"Token {auth_header_value}"

ADMIN_HEADERS = {
    "Authorization": auth_header_value,
    "Content-Type": "application/json",
}

SDK_HEADERS = {
    "X-Environment-Key": SERVER_KEY or ENV_KEY,
    "Content-Type": "application/json",
}


def get_project_and_env(client: httpx.Client) -> tuple[int, int]:
    r = client.get(f"{API_URL}/api/v1/environments/{ENV_KEY}/", headers=ADMIN_HEADERS)
    r.raise_for_status()
    env_data = r.json()
    return env_data["project"], env_data["id"]


def get_feature_state(client: httpx.Client, feature_id: int) -> dict:
    r = client.get(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/featurestates/",
        params={"feature": feature_id},
        headers=ADMIN_HEADERS,
    )
    r.raise_for_status()
    results = r.json().get("results", [])
    assert results, f"No featurestate found for feature {feature_id}"
    return results[0]


def get_segment_override(client: httpx.Client, feature_id: int, segment_id: int) -> dict:
    r = client.get(
        f"{API_URL}/api/v1/features/feature-segments/",
        params={"feature": feature_id, "segment": segment_id},
        headers=ADMIN_HEADERS,
    )
    r.raise_for_status()
    results = r.json().get("results", [])
    assert results, "Segment override not found"
    return results[0]


def list_identity_overrides(client: httpx.Client, feature_id: int) -> list[dict]:
    r = client.get(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/featurestates/",
        params={"feature": feature_id, "anyIdentity": "true"},
        headers=ADMIN_HEADERS,
    )
    r.raise_for_status()
    return [fs for fs in r.json().get("results", []) if fs.get("identity") is not None]


def update_feature_enabled(client: httpx.Client, env_id: int, feature_id: int, enabled: bool) -> None:
    fs = get_feature_state(client, feature_id)
    r = client.patch(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/featurestates/{fs['id']}/",
        headers=ADMIN_HEADERS,
        json={"enabled": enabled},
    )
    if r.status_code == 200:
        return
    # If environment uses v2 feature versioning
    draft = client.post(
        f"{API_URL}/api/v1/environments/{env_id}/features/{feature_id}/versions/",
        headers=ADMIN_HEADERS,
    )
    draft.raise_for_status()
    version_uuid = draft.json()["uuid"]
    fs_in_ver = client.get(
        f"{API_URL}/api/v1/environments/{env_id}/features/{feature_id}/versions/{version_uuid}/featurestates/",
        headers=ADMIN_HEADERS,
    )
    fs_in_ver.raise_for_status()
    ver_fs_id = fs_in_ver.json()[0]["id"]
    client.patch(
        f"{API_URL}/api/v1/environments/{env_id}/features/{feature_id}/versions/{version_uuid}/featurestates/{ver_fs_id}/",
        headers=ADMIN_HEADERS,
        json={"enabled": enabled},
    ).raise_for_status()
    client.post(
        f"{API_URL}/api/v1/environments/{env_id}/features/{feature_id}/versions/{version_uuid}/publish/",
        headers=ADMIN_HEADERS,
    ).raise_for_status()


def create_identity_override(client: httpx.Client, identity_id: int, feature_id: int, enabled: bool) -> int:
    r = client.post(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/identities/{identity_id}/featurestates/",
        headers=ADMIN_HEADERS,
        json={"feature": feature_id, "enabled": enabled},
    )
    if r.status_code == 201:
        return r.json()["id"]
    r = client.post(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/featurestates/",
        headers=ADMIN_HEADERS,
        json={"feature": feature_id, "identity": identity_id, "enabled": enabled},
    )
    r.raise_for_status()
    return r.json()["id"]


def delete_identity_override(client: httpx.Client, identity_id: int, override_id: int) -> None:
    r = client.delete(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/identities/{identity_id}/featurestates/{override_id}/",
        headers=ADMIN_HEADERS,
    )
    if r.status_code == 204:
        return
    client.delete(
        f"{API_URL}/api/v1/environments/{ENV_KEY}/featurestates/{override_id}/",
        headers=ADMIN_HEADERS,
    ).raise_for_status()


def run_suite() -> None:
    suffix = uuid.uuid4().hex[:8]
    flag_name = f"flagpilot_verify_{suffix}"
    segment_name = f"flagpilot_seg_{suffix}"
    feature_id = None
    segment_id = None
    identity_id = None

    print(f"Target Flagsmith API: {API_URL}")
    print(f"Pinned Image Target: flagsmith/flagsmith:2.109.0")

    with httpx.Client(timeout=15.0) as client:
        try:
            project_id, env_id = get_project_and_env(client)

            # V1: Create flag with default OFF -> GET returns default OFF
            r = client.post(
                f"{API_URL}/api/v1/projects/{project_id}/features/",
                headers=ADMIN_HEADERS,
                json={"name": flag_name, "default_enabled": False},
            )
            r.raise_for_status()
            feature_id = r.json()["id"]

            fs = get_feature_state(client, feature_id)
            assert fs["enabled"] is False, f"Expected default OFF, got {fs['enabled']}"
            print("V1 PASS: Create flag with default OFF -> GET returns default OFF")

            # V2: Set segment threshold to 10 -> GET returns 10; update to 25 -> GET returns 25
            r = client.post(
                f"{API_URL}/api/v1/projects/{project_id}/segments/",
                headers=ADMIN_HEADERS,
                json={
                    "name": segment_name,
                    "project": project_id,
                    "rules": [
                        {
                            "type": "ALL",
                            "rules": [
                                {
                                    "type": "ANY",
                                    "conditions": [
                                        {
                                            "operator": "LESS_THAN",
                                            "property": "bucket",
                                            "value": "10",
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                },
            )
            r.raise_for_status()
            segment = r.json()
            segment_id = segment["id"]

            r = client.post(
                f"{API_URL}/api/v1/features/feature-segments/",
                headers=ADMIN_HEADERS,
                json={
                    "feature": feature_id,
                    "segment": segment_id,
                    "environment": env_id,
                    "enabled": True,
                    "priority": 0,
                },
            )
            r.raise_for_status()
            feat_seg_id = r.json()["id"]

            r = client.get(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
            )
            r.raise_for_status()
            cond = r.json()["rules"][0]["rules"][0]["conditions"][0]
            assert cond["value"] == "10", f"Expected threshold 10, got {cond['value']}"

            # Update threshold to 25
            seg_payload = r.json()
            seg_payload["rules"][0]["rules"][0]["conditions"][0]["value"] = "25"
            r = client.put(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
                json=seg_payload,
            )
            r.raise_for_status()

            r = client.get(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
            )
            r.raise_for_status()
            cond_updated = r.json()["rules"][0]["rules"][0]["conditions"][0]
            assert cond_updated["value"] == "25", f"Expected threshold 25, got {cond_updated['value']}"
            print("V2 PASS: Segment threshold changed 10 -> 25 and verified via GET")

            # V3: Set identity override -> GET returns it; clear overrides -> GET returns empty
            r = client.post(
                f"{API_URL}/api/v1/environments/{ENV_KEY}/identities/",
                headers=ADMIN_HEADERS,
                json={"identifier": f"override_user_{suffix}"},
            )
            r.raise_for_status()
            identity_id = r.json()["id"]

            override_fs_id = create_identity_override(client, identity_id, feature_id, True)

            overrides = list_identity_overrides(client, feature_id)
            assert len(overrides) == 1, f"Expected 1 override, got {len(overrides)}"

            delete_identity_override(client, identity_id, override_fs_id)

            overrides_after = list_identity_overrides(client, feature_id)
            assert len(overrides_after) == 0, f"Expected 0 overrides, got {len(overrides_after)}"
            print("V3 PASS: Identity override set and cleared via GET verification")

            # V4: Restore sequence (default ON + threshold 50 + override -> restore OFF + threshold 0 + clear)
            update_feature_enabled(client, env_id, feature_id, True)

            seg_payload["rules"][0]["rules"][0]["conditions"][0]["value"] = "50"
            client.put(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
                json=seg_payload,
            ).raise_for_status()

            ov_id = create_identity_override(client, identity_id, feature_id, True)

            # Execute baseline restore
            update_feature_enabled(client, env_id, feature_id, False)

            seg_payload["rules"][0]["rules"][0]["conditions"][0]["value"] = "0"
            client.put(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
                json=seg_payload,
            ).raise_for_status()

            delete_identity_override(client, identity_id, ov_id)

            # Verify exact baseline match
            restored_fs = get_feature_state(client, feature_id)
            restored_seg = client.get(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
            ).json()
            restored_thresh = restored_seg["rules"][0]["rules"][0]["conditions"][0]["value"]
            restored_overrides = list_identity_overrides(client, feature_id)

            assert restored_fs["enabled"] is False
            assert restored_thresh == "0"
            assert len(restored_overrides) == 0
            print("V4 PASS: Full restore sequence verified against baseline")

            # V5: Bucket trait evaluation (threshold 10: bucket=5 exposed, bucket=50 unexposed)
            seg_payload["rules"][0]["rules"][0]["conditions"][0]["value"] = "10"
            client.put(
                f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                headers=ADMIN_HEADERS,
                json=seg_payload,
            ).raise_for_status()

            def eval_identity(ident: str, bucket_val: int) -> bool:
                res = client.post(
                    f"{API_URL}/api/v1/identities/",
                    headers=SDK_HEADERS,
                    json={
                        "identifier": ident,
                        "traits": [{"trait_key": "bucket", "trait_value": bucket_val}],
                    },
                )
                res.raise_for_status()
                flags = res.json().get("flags", [])
                match = next((f for f in flags if f["feature"]["name"] == flag_name), None)
                assert match is not None, f"Flag {flag_name} missing in evaluation response"
                return bool(match["enabled"])

            exposed_a = eval_identity(f"user_a_{suffix}", 5)
            exposed_b = eval_identity(f"user_b_{suffix}", 50)
            assert exposed_a is True, f"Expected bucket=5 exposed (True), got {exposed_a}"
            assert exposed_b is False, f"Expected bucket=50 unexposed (False), got {exposed_b}"
            print("V5 PASS: Trait evaluation confirmed bucket=5 exposed, bucket=50 unexposed")
            print("\nALL CHECKS PASSED (V1-V5). Ready for Day 2 build.")

        finally:
            if feature_id:
                client.delete(
                    f"{API_URL}/api/v1/projects/{project_id}/features/{feature_id}/",
                    headers=ADMIN_HEADERS,
                )
            if segment_id:
                client.delete(
                    f"{API_URL}/api/v1/projects/{project_id}/segments/{segment_id}/",
                    headers=ADMIN_HEADERS,
                )
            if identity_id:
                client.delete(
                    f"{API_URL}/api/v1/environments/{ENV_KEY}/identities/{identity_id}/",
                    headers=ADMIN_HEADERS,
                )


if __name__ == "__main__":
    run_suite()