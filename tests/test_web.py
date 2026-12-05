"""API and static UI tests for recon_checker.web."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from generate_sample_data import generate_datasets
from recon_checker.web import create_app


def test_web_ui_health_and_index(tmp_path: Path) -> None:
    app = create_app(runs_dir=tmp_path / "runs", sample_dir=tmp_path / "sample")
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    assert "Reconciliation Checker" in home.text

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["sample_available"] is False


def test_web_reconcile_upload_pass_fail_and_downloads(tmp_path: Path) -> None:
    app = create_app(runs_dir=tmp_path / "runs", sample_dir=tmp_path / "sample")
    client = TestClient(app)

    cfg_yaml = """
keys: [transaction_id]
amount_column:
  source: amount
  target: amount
tolerance: 0.01
"""
    src_bytes = b"transaction_id,amount\nT1,100.00\nT2,200.00\n"
    tgt_bytes = b"transaction_id,amount\nt1,100.0\nt2,200.0\n"

    resp = client.post(
        "/api/reconcile",
        files={
            "source_file": ("ledger.csv", src_bytes, "text/csv"),
            "target_file": ("bank.csv", tgt_bytes, "text/csv"),
        },
        data={"config_yaml": cfg_yaml},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall_status"] == "PASS"
    assert body["exit_code"] == 0
    assert body["counts"]["matched_within_tol"] == 2
    assert body["variance_bridge"]["unexplained_residual"] == 0.0
    assert "reconciliation_report.xlsx" in body["downloads"]
    assert "data_quality.csv" in body["downloads"]

    # Download Excel and Audit log
    xlsx_resp = client.get(body["downloads"]["reconciliation_report.xlsx"])
    assert xlsx_resp.status_code == 200
    assert len(xlsx_resp.content) > 500

    log_resp = client.get(body["downloads"]["recon_audit.log"])
    assert log_resp.status_code == 200
    assert "AUDIT_RECORD" in log_resp.text

    # Run history lists the run
    runs_resp = client.get("/api/runs")
    assert runs_resp.status_code == 200
    assert len(runs_resp.json()) == 1

    # Invalid run_id / path traversal blocked
    assert client.get("/api/runs/not-a-uuid/download/recon_audit.log").status_code == 400
    assert client.get(f"/api/runs/{body['run_id']}/download/..%2Fconfig.yaml").status_code == 404


def test_web_reconcile_sample_mode_and_errors(tmp_path: Path) -> None:
    sample_dir = tmp_path / "sample"
    generate_datasets(sample_dir, num_rows=900, seed=7, inject_issues=True)
    generate_datasets(sample_dir, num_rows=900, seed=7, inject_issues=False)

    repo_cfg = Path(__file__).resolve().parent.parent / "config.example.yaml"
    app = create_app(
        runs_dir=tmp_path / "runs",
        sample_dir=sample_dir,
        example_config_path=repo_cfg,
    )
    client = TestClient(app)

    hdr_resp = client.post("/api/inspect-headers", data={"use_sample": "true"})
    assert hdr_resp.status_code == 200
    assert "txn_id" in hdr_resp.json()["source_columns"]

    # Clean sample preset -> PASS (exit code 0)
    clean_resp = client.post(
        "/api/reconcile",
        data={
            "use_sample": "true",
            "sample_variant": "clean",
            "config_yaml": repo_cfg.read_text(encoding="utf-8"),
            "no_matched_sheet": "true",
        },
    )
    assert clean_resp.status_code == 200
    clean_data = clean_resp.json()
    assert clean_data["overall_status"] == "PASS"
    assert clean_data["exit_code"] == 0
    assert len(clean_data["previews"]["matched"]["rows"]) > 0

    resp = client.post(
        "/api/reconcile",
        data={"use_sample": "true", "config_yaml": repo_cfg.read_text(encoding="utf-8")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["overall_status"] == "FAIL"
    assert data["exit_code"] == 1
    assert data["counts"]["true_mismatches"] == 25
    assert data["variance_bridge"]["unexplained_residual"] == 0.0
    assert "charts" in data
    assert len(data["charts"]["outcome_breakdown"]) == 6
    assert data["charts"]["controls_summary"]["total"] == 8
    assert len(data["charts"]["mismatch_buckets"]) == 4
    assert len(data["charts"]["top_variances"]) > 0
    assert len(data["charts"]["daily_volume"]) > 0

    # Missing upload without use_sample returns 400
    bad_resp = client.post("/api/reconcile", data={"use_sample": "false", "config_yaml": "keys: [a]\namount_column: b"})
    assert bad_resp.status_code == 400
