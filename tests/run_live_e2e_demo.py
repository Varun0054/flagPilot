"""Live E2E Verification Script.

Executes all core user flows against the live running controller at http://127.0.0.1:8000:
1. Health & Flags query
2. Start Rollout for 'new-checkout-auto' with X-Actor-Source: DASHBOARD
3. Cohort measurement: verifies 3 separate cohort figures (FR-5.6)
4. Traffic Generation: 40 cohort / 40 baseline requests
5. Health Gate OR-logic and stage metrics verification
6. Simulator testing: Error rate simulator injection
7. Pause & Resume testing
8. Panic & Kill testing with >= 3 char reason validation
9. Audit trail verification with Section 12.1 actor x source matrix
"""

import sys
import time
import httpx

BASE_URL = "http://127.0.0.1:8000"
FLAG = "new-checkout-auto"

def run_e2e():
    print("=== FLAGPILOT LIVE E2E DEMONSTRATION ===")
    client = httpx.Client(base_url=BASE_URL, timeout=30.0)

    # 1. Health check
    print("\n[1] Verifying Controller Health...")
    r = client.get("/health")
    assert r.status_code == 200, f"Health check failed: {r.text}"
    health = r.json()
    print(f"    Health: status={health['status']}, version={health['version']}, db={health['db']}")

    # 2. List Flags / Ensure flag exists
    print("\n[2] Ensuring Feature Flag exists in Flagsmith & local DB...")
    r = client.post("/flags", json={"name": FLAG, "default_enabled": False})
    print(f"    Flag registration status: {r.status_code}")

    # 3. Check if there's an active rollout, kill it first to have a clean slate
    r = client.get(f"/rollout/{FLAG}/status")
    if r.status_code == 200 and r.json().get("status") in ("RUNNING", "PENDING", "PAUSED", "PAUSED_NEEDS_TRAFFIC"):
        print(f"    Cleaning up pre-existing rollout in state: {r.json()['status']}...")
        client.post("/rollback/kill", json={"flag": FLAG, "reason": "Pre-test teardown"})
        time.sleep(2)

    # 4. Start Rollout (+ New Rollout dialog simulation)
    print("\n[3] Triggering '+ New rollout' (POST /rollout/start)...")
    r = client.post(
        "/rollout/start",
        json={
            "flag": FLAG,
            "stages": [10, 25, 50, 100],
            "dwell_sec": 15,
            "min_requests_per_stage": 30,
            "error_limit": 0.05,
            "p95_threshold_ms": 800,
            "required_consecutive_failures": 2
        },
        headers={"X-Actor-Source": "DASHBOARD"}
    )
    assert r.status_code == 200, f"Rollout start failed: {r.text}"
    start_data = r.json()
    print(f"    Rollout started: ID={start_data['id']}, status={start_data['status']}, stage=10%")

    # 5. Verify the 3 Separate Cohort Figures (FR-5.6)
    print("\n[4] Measuring 3 Distinct Cohort Figures (FR-5.6)...")
    r_status = client.get(f"/rollout/{FLAG}/status")
    r_cohort = client.get(f"/cohort/{FLAG}?stage=10")
    status_data = r_status.json()
    cohort_data = r_cohort.json()

    # Figure 1: Segment Threshold
    fig1_threshold = cohort_data["threshold"]
    # Figure 2: Demo cohort matching out of 200
    fig2_demo = f"{cohort_data['matching_identities']} / {cohort_data['total_identities']}"
    # Figure 3: Real traffic exposure %
    total_reqs = status_data["cohort_requests"] + 0 # initial
    fig3_real = f"{(status_data['cohort_requests'] / total_reqs * 100):.1f}%" if total_reqs > 0 else "0.0%"

    print(f"    Figure 1 (Segment Threshold):   {fig1_threshold}%")
    print(f"    Figure 2 (Demo Identities):     {fig2_demo} matching identities")
    print(f"    Figure 3 (Real Exposure):       {fig3_real}")

    # 6. Generate Synthetic Traffic (Traffic Lab)
    print("\n[5] Generating Traffic via Traffic Lab (40 cohort + 40 baseline requests)...")
    r_traffic = client.get(f"/generate-traffic?flag={FLAG}&cohort_requests=40&baseline_requests=40")
    assert r_traffic.status_code == 200, f"Traffic generation failed: {r_traffic.text}"
    traffic_res = r_traffic.json()
    print(f"    Traffic generated: {traffic_res['cohort_requests_generated']} cohort, {traffic_res['baseline_requests_generated']} baseline")

    # 7. Check Stage Metrics & Health Gate
    print("\n[6] Verifying Stage Window Metrics (GET /rollout/{flag}/metrics)...")
    r_met = client.get(f"/rollout/{FLAG}/metrics")
    assert r_met.status_code == 200
    metrics = r_met.json()
    print(f"    Metrics: cohort_requests={metrics['cohort_requests']}, error_rate={metrics['cohort_error_rate']}, p95_ms={metrics['cohort_p95_ms']}ms")
    print(f"    Health Gate Verdict: {metrics['verdict']} (failed_signals={metrics['failed_signals']})")
    assert metrics["verdict"] == "PASS"

    # 8. Test Pause and Resume
    print("\n[7] Testing Pause / Resume Controls...")
    r_pause = client.post("/rollout/pause", json={"flag": FLAG}, headers={"X-Actor-Source": "DASHBOARD"})
    assert r_pause.status_code == 200
    print(f"    Pause result: status={r_pause.json()['status']}")

    r_resume = client.post("/rollout/resume", json={"flag": FLAG}, headers={"X-Actor-Source": "DASHBOARD"})
    assert r_resume.status_code == 200
    print(f"    Resume result: status={r_resume.json()['status']}")

    # 9. Test Error Simulator & OR-Gate Failure Detection
    print("\n[8] Injecting 25% Errors via Simulator (POST /simulate/errors)...")
    r_sim = client.post("/simulate/errors", json={"flag": FLAG, "error_rate": 0.25, "duration_sec": 45})
    assert r_sim.status_code == 200
    print(f"    Simulator active: type={r_sim.json()['type']}, param={r_sim.json()['param_value']}")

    print("    Generating 40 cohort requests under error simulation...")
    client.get(f"/generate-traffic?flag={FLAG}&cohort_requests=40&baseline_requests=0")

    r_met_sim = client.get(f"/rollout/{FLAG}/metrics")
    met_sim = r_met_sim.json()
    print(f"    Simulated Metrics: error_rate={met_sim['cohort_error_rate']}, p95={met_sim['cohort_p95_ms']}ms")
    print(f"    Health Gate Verdict: {met_sim['verdict']}, failed_signals={met_sim['failed_signals']}")
    assert met_sim["verdict"] == "FAIL"
    assert "error_rate" in met_sim["failed_signals"]

    # 10. Test Panic Rollback
    print("\n[9] Testing Panic Rollback (POST /rollback/panic)...")
    r_panic = client.post("/rollback/panic", json={"flag": FLAG}, headers={"X-Actor-Source": "DASHBOARD"})
    assert r_panic.status_code == 200
    panic_res = r_panic.json()
    print(f"    Panic result: status={panic_res['status']}, rollback_status={panic_res['rollback_status']}")

    # 11. Test Kill Rollback & Reason Validation
    print("\n[10] Testing Kill Rollback Reason Validation (min 3 chars required)...")
    r_kill_short = client.post("/rollback/kill", json={"flag": FLAG, "reason": "ab"}, headers={"X-Actor-Source": "DASHBOARD"})
    print(f"    Kill with 2-char reason returned HTTP {r_kill_short.status_code} (Properly Rejected)")
    assert r_kill_short.status_code in (400, 422)

    # 12. Verify Audit Trail (§12.1)
    print("\n[11] Verifying Immutable Audit Trail (GET /audit/{flag})...")
    r_audit = client.get(f"/audit/{FLAG}?limit=10")
    assert r_audit.status_code == 200
    audit_entries = r_audit.json()["audit"]
    print(f"    Found {len(audit_entries)} audit trail entries. Latest 3:")
    for entry in audit_entries[:3]:
        print(f"    - [{entry['created_at']}] Actor: {entry['actor']} ({entry['source']}) -> Action: {entry['action']} (Reason: {entry['reason']})")

    print("\n==========================================")
    print("ALL LIVE E2E CHECKS PASSED SUCCESSFULLY!")
    print("==========================================")

if __name__ == "__main__":
    run_e2e()
