"""FlagPilot Controller - Flagsmith Integration Client.

Implements Sections 3.2, 6.1, 9.3, and 9.6 Flagsmith interaction and verification.
Compatible with pinned image flagsmith/flagsmith:2.109.0 as verified by tests/verify_flagsmith.py.
"""

import json
import logging
import httpx
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Tuple, List
from controller.config import settings

logger = logging.getLogger("flagpilot.flagsmith")


class FlagsmithClient:
    def __init__(self) -> None:
        self.api_url = settings.flagsmith_api_url_external.rstrip("/")
        self.api_key = settings.flagsmith_api_key.strip()
        self.env_key = settings.flagsmith_environment_id.strip()
        
        auth_val = self.api_key
        if not (auth_val.startswith("Token ") or auth_val.startswith("Api-Key ") or auth_val.startswith("Bearer ")):
            if auth_val.startswith("api."):
                auth_val = f"Api-Key {auth_val}"
            else:
                auth_val = f"Token {auth_val}"

        self.admin_headers = {
            "Authorization": auth_val,
            "Content-Type": "application/json",
        }
        self.sdk_headers = {
            "X-Environment-Key": self.env_key,
            "Content-Type": "application/json",
        }
        self._project_id: Optional[int] = None
        self._env_id: Optional[int] = None

    def _get_client(self) -> httpx.Client:
        return httpx.Client(timeout=15.0)

    def get_project_and_env(self) -> Tuple[int, int]:
        if self._project_id and self._env_id:
            return self._project_id, self._env_id
        with self._get_client() as client:
            r = client.get(f"{self.api_url}/api/v1/environments/{self.env_key}/", headers=self.admin_headers)
            r.raise_for_status()
            env_data = r.json()
            self._project_id = env_data["project"]
            self._env_id = env_data["id"]
            return self._project_id, self._env_id

    def get_feature(self, flag_name: str) -> Optional[Dict[str, Any]]:
        project_id, _ = self.get_project_and_env()
        with self._get_client() as client:
            r = client.get(
                f"{self.api_url}/api/v1/projects/{project_id}/features/",
                params={"search": flag_name},
                headers=self.admin_headers,
            )
            r.raise_for_status()
            results = r.json().get("results", [])
            for feat in results:
                if feat["name"] == flag_name:
                    return feat
            return None

    def create_feature_if_missing(self, flag_name: str, default_enabled: bool = False) -> Dict[str, Any]:
        feat = self.get_feature(flag_name)
        if feat:
            return feat
        project_id, _ = self.get_project_and_env()
        with self._get_client() as client:
            r = client.post(
                f"{self.api_url}/api/v1/projects/{project_id}/features/",
                headers=self.admin_headers,
                json={"name": flag_name, "default_enabled": default_enabled},
            )
            r.raise_for_status()
            return r.json()

    def get_segment(self, segment_name: str) -> Optional[Dict[str, Any]]:
        project_id, _ = self.get_project_and_env()
        with self._get_client() as client:
            r = client.get(
                f"{self.api_url}/api/v1/projects/{project_id}/segments/",
                params={"include_feature_specific": "true"},
                headers=self.admin_headers,
            )
            r.raise_for_status()
            results = r.json().get("results", [])
            for seg in results:
                if seg["name"] == segment_name:
                    return seg
            return None

    def get_or_create_segment(self, flag_name: str, threshold: int) -> Dict[str, Any]:
        project_id, _ = self.get_project_and_env()
        segment_name = f"{flag_name}_seg"
        seg = self.get_segment(segment_name)
        rule_payload = [
            {
                "type": "ALL",
                "rules": [
                    {
                        "type": "ANY",
                        "conditions": [
                            {
                                "operator": "LESS_THAN",
                                "property": "bucket",
                                "value": str(threshold),
                            }
                        ],
                    }
                ],
            }
        ]
        with self._get_client() as client:
            if seg:
                seg_id = seg["id"]
                seg["rules"] = rule_payload
                r = client.put(
                    f"{self.api_url}/api/v1/projects/{project_id}/segments/{seg_id}/",
                    headers=self.admin_headers,
                    json=seg,
                )
                r.raise_for_status()
                return r.json()
            else:
                r = client.post(
                    f"{self.api_url}/api/v1/projects/{project_id}/segments/",
                    headers=self.admin_headers,
                    json={
                        "name": segment_name,
                        "project": project_id,
                        "rules": rule_payload,
                    },
                )
                r.raise_for_status()
                return r.json()

    def set_feature_enabled(self, feature_id: int, enabled: bool) -> None:
        """Sets the environment default enabled state (handles both legacy and v2 versioning)."""
        _, env_id = self.get_project_and_env()
        with self._get_client() as client:
            # Check current feature state
            r = client.get(
                f"{self.api_url}/api/v1/environments/{self.env_key}/featurestates/",
                params={"feature": feature_id},
                headers=self.admin_headers,
            )
            r.raise_for_status()
            results = r.json().get("results", [])
            if not results:
                raise RuntimeError(f"No featurestate found for feature {feature_id}")
            fs = results[0]
            if fs["enabled"] == enabled:
                return

            # Try direct patch
            patch_res = client.patch(
                f"{self.api_url}/api/v1/environments/{self.env_key}/featurestates/{fs['id']}/",
                headers=self.admin_headers,
                json={"enabled": enabled},
            )
            if patch_res.status_code == 200:
                return

            # v2 versioning fallback
            draft = client.post(
                f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/",
                headers=self.admin_headers,
            )
            draft.raise_for_status()
            vuuid = draft.json()["uuid"]
            fs_in_ver = client.get(
                f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/{vuuid}/featurestates/",
                headers=self.admin_headers,
            ).json()
            if fs_in_ver:
                ver_fs_id = fs_in_ver[0]["id"]
                client.patch(
                    f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/{vuuid}/featurestates/{ver_fs_id}/",
                    headers=self.admin_headers,
                    json={"enabled": enabled},
                ).raise_for_status()
            client.post(
                f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/{vuuid}/publish/",
                headers=self.admin_headers,
            ).raise_for_status()

    def set_threshold(self, flag_name: str, threshold: int) -> int:
        """Set segment rule threshold for the flag and ensure override is active."""
        feat = self.get_feature(flag_name)
        if not feat:
            raise ValueError(f"Flag {flag_name} not found in Flagsmith")
        feature_id = feat["id"]
        _, env_id = self.get_project_and_env()
        seg = self.get_or_create_segment(flag_name, threshold)
        segment_id = seg["id"]

        with self._get_client() as client:
            # Ensure feature-segment mapping exists
            r_fs = client.get(
                f"{self.api_url}/api/v1/features/feature-segments/",
                params={"feature": feature_id, "segment": segment_id},
                headers=self.admin_headers,
            )
            if r_fs.status_code == 200 and not r_fs.json().get("results"):
                client.post(
                    f"{self.api_url}/api/v1/features/feature-segments/",
                    headers=self.admin_headers,
                    json={
                        "feature": feature_id,
                        "segment": segment_id,
                        "environment": env_id,
                        "enabled": True,
                        "priority": 0,
                    },
                )

            # In v2 feature versioning, also ensure segment override is in a published version
            try:
                draft = client.post(
                    f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/",
                    headers=self.admin_headers,
                ).json()
                vuuid = draft["uuid"]
                client.post(
                    f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/{vuuid}/featurestates/",
                    headers=self.admin_headers,
                    json={
                        "enabled": True,
                        "feature_segment": {"segment": segment_id, "priority": 0},
                        "feature_state_value": {"type": "unicode", "string_value": None},
                    },
                )
                client.post(
                    f"{self.api_url}/api/v1/environments/{env_id}/features/{feature_id}/versions/{vuuid}/publish/",
                    headers=self.admin_headers,
                )
            except Exception as e:
                logger.debug(f"Version publish note: {e}")

        return threshold

    def get_current_threshold(self, flag_name: str) -> int:
        segment_name = f"{flag_name}_seg"
        seg = self.get_segment(segment_name)
        if not seg:
            return 0
        try:
            cond = seg["rules"][0]["rules"][0]["conditions"][0]
            return int(cond["value"])
        except Exception:
            return 0

    def get_verification_state(self, flag_name: str) -> Dict[str, Any]:
        """GET-verify current default, threshold, and overrides for the flag."""
        feat = self.get_feature(flag_name)
        if not feat:
            return {"exists": False, "default_enabled": False, "threshold": 0, "overrides": []}
        
        feature_id = feat["id"]
        threshold = self.get_current_threshold(flag_name)

        with self._get_client() as client:
            r_fs = client.get(
                f"{self.api_url}/api/v1/environments/{self.env_key}/featurestates/",
                params={"feature": feature_id},
                headers=self.admin_headers,
            )
            r_fs.raise_for_status()
            results = r_fs.json().get("results", [])
            default_enabled = results[0]["enabled"] if results else False

            r_ov = client.get(
                f"{self.api_url}/api/v1/environments/{self.env_key}/featurestates/",
                params={"feature": feature_id, "anyIdentity": "true"},
                headers=self.admin_headers,
            )
            r_ov.raise_for_status()
            overrides = [x for x in r_ov.json().get("results", []) if x.get("identity") is not None]

            return {
                "exists": True,
                "feature_id": feature_id,
                "default_enabled": default_enabled,
                "threshold": threshold,
                "overrides": overrides,
            }

    def clear_overrides(self, flag_name: str) -> int:
        """Clear all identity overrides for this feature."""
        feat = self.get_feature(flag_name)
        if not feat:
            return 0
        feature_id = feat["id"]
        cleared = 0
        with self._get_client() as client:
            r_ov = client.get(
                f"{self.api_url}/api/v1/environments/{self.env_key}/featurestates/",
                params={"feature": feature_id, "anyIdentity": "true"},
                headers=self.admin_headers,
            )
            if r_ov.status_code == 200:
                for item in r_ov.json().get("results", []):
                    ident_id = item.get("identity")
                    fs_id = item.get("id")
                    if ident_id and fs_id:
                        # Try identity-specific delete first
                        del_r = client.delete(
                            f"{self.api_url}/api/v1/environments/{self.env_key}/identities/{ident_id}/featurestates/{fs_id}/",
                            headers=self.admin_headers,
                        )
                        if del_r.status_code not in [200, 204]:
                            client.delete(
                                f"{self.api_url}/api/v1/environments/{self.env_key}/featurestates/{fs_id}/",
                                headers=self.admin_headers,
                            )
                        cleared += 1
        return cleared

    def snapshot_baseline(self, flag_name: str) -> Dict[str, Any]:
        """Snapshot baseline state before starting rollout (FR-6.2, FR-6.3)."""
        feat = self.create_feature_if_missing(flag_name, default_enabled=False)
        v_state = self.get_verification_state(flag_name)
        baseline = {
            "flag_name": flag_name,
            "feature_id": feat["id"],
            "default_enabled": v_state["default_enabled"],
            "threshold": v_state["threshold"],
            "overrides_count": len(v_state["overrides"]),
            "environment_id": self.env_key,
            "snapshotted_at": datetime.now(timezone.utc).isoformat(),
        }
        return baseline


flagsmith_client = FlagsmithClient()
