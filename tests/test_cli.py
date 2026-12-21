import json
import subprocess
import sys


def run_cli(args, cwd=None):
    return subprocess.run(
        [sys.executable, "-m", "pyfit", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )


def test_help_flag_prints_usage():
    result = run_cli(["-h"])
    assert result.returncode == 0
    assert "Job spec example" in result.stdout
    assert "--job" in result.stdout


def test_no_arguments_prints_help_and_exits_nonzero():
    result = run_cli([])
    assert result.returncode != 0
    assert "Job spec example" in result.stdout
    assert "--job" in result.stdout


def test_missing_job_path_reports_a_clear_error(tmp_path):
    out = tmp_path / "nest"
    result = run_cli(["-o", str(out)])
    assert result.returncode != 0
    assert "-j/--job" in result.stderr


def test_missing_output_path_reports_a_clear_error(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 5, "height": 5},
                "parts": [
                    {"name": "sq", "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "quantity": 1}
                ],
            }
        )
    )
    result = run_cli(["-j", str(job)])
    assert result.returncode != 0
    assert "-o/--output" in result.stderr


def test_inline_polygon_job_nests_successfully_and_writes_expected_files(tmp_path):
    job_path = tmp_path / "job.json"
    job_path.write_text(
        json.dumps(
            {
                "sheet": {"width": 3, "height": 2},
                "parts": [
                    {
                        "name": "sq",
                        "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]],
                        "quantity": 6,
                        "allow_mirror": False,
                    }
                ],
            }
        )
    )
    out = tmp_path / "nest"

    result = run_cli(["-j", str(job_path), "-o", str(out), "-R", "90"])

    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["sheets_used"] == 1
    assert report["utilization_by_sheet"][0] == 1.0
    assert len(report["placements"]) == 6

    sheet_file = out.parent / "nest_sheet1.dxf"
    report_file = out.parent / "nest_report.json"
    assert sheet_file.exists()
    assert report_file.exists()
    assert json.loads(report_file.read_text()) == report


def test_dxf_sourced_job_nests_successfully(tmp_path):
    pylair_output = None
    try:
        import pylair.output as pylair_output
    except ImportError:
        import pytest

        pytest.skip("pylair not installed")

    triangle_path = tmp_path / "facetype1.dxf"
    pylair_output.OutputFaceTemplateDXF((3.0, 4.0, 5.0), str(triangle_path))

    job_path = tmp_path / "job.json"
    job_path.write_text(
        json.dumps(
            {
                "sheet": {"width": 12, "height": 12},
                "parts": [
                    {"name": "tri", "dxf": str(triangle_path), "quantity": 4, "allow_mirror": True}
                ],
            }
        )
    )
    out = tmp_path / "nest"

    result = run_cli(["-j", str(job_path), "-o", str(out), "-R", "30"])

    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert len(report["placements"]) == 4


def test_preview_flag_writes_one_png_per_sheet(tmp_path):
    job_path = tmp_path / "job.json"
    job_path.write_text(
        json.dumps(
            {
                "sheet": {"width": 2, "height": 2},
                "parts": [
                    {
                        "name": "sq",
                        "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]],
                        "quantity": 5,  # 4 fit per sheet -> forces a 2nd sheet
                        "allow_mirror": False,
                    }
                ],
            }
        )
    )
    out = tmp_path / "nest"

    result = run_cli(["-j", str(job_path), "-o", str(out), "-R", "90", "-P"])

    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["sheets_used"] == 2

    for n in (1, 2):
        png_file = out.parent / f"nest_sheet{n}.png"
        assert png_file.exists()
        assert png_file.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert str(png_file) in report["files_written"]


def test_no_preview_flag_means_no_png_files(tmp_path):
    job_path = tmp_path / "job.json"
    job_path.write_text(
        json.dumps(
            {
                "sheet": {"width": 3, "height": 2},
                "parts": [
                    {
                        "name": "sq",
                        "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]],
                        "quantity": 6,
                        "allow_mirror": False,
                    }
                ],
            }
        )
    )
    out = tmp_path / "nest"

    result = run_cli(["-j", str(job_path), "-o", str(out), "-R", "90"])

    assert result.returncode == 0
    assert not (out.parent / "nest_sheet1.png").exists()


def test_nonpositive_rotation_step_reports_a_clear_error(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 5, "height": 5},
                "parts": [
                    {"name": "sq", "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "quantity": 1}
                ],
            }
        )
    )
    out = tmp_path / "nest"

    for step in ["0", "-5", "400"]:
        result = run_cli(["-j", str(job), "-o", str(out), "-R", step])
        assert result.returncode != 0
        assert "rotation-step" in result.stderr.lower()


def test_progress_heartbeat_is_printed_to_stderr_by_default(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 3, "height": 2},
                "parts": [
                    {
                        "name": "sq",
                        "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]],
                        "quantity": 6,
                        "allow_mirror": False,
                    }
                ],
            }
        )
    )
    out = tmp_path / "nest"

    result = run_cli(["-j", str(job), "-o", str(out), "-R", "90"])

    assert result.returncode == 0
    assert "placed" in result.stderr.lower()
    assert "checking sheet" in result.stderr.lower()
    # the heartbeat is on stderr, not mixed into stdout's JSON report
    assert "placed" not in result.stdout.lower()


def test_quiet_flag_suppresses_the_progress_heartbeat(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 3, "height": 2},
                "parts": [
                    {
                        "name": "sq",
                        "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]],
                        "quantity": 6,
                        "allow_mirror": False,
                    }
                ],
            }
        )
    )
    out = tmp_path / "nest"

    result = run_cli(["-j", str(job), "-o", str(out), "-R", "90", "-q"])

    assert result.returncode == 0
    assert result.stderr == ""


def _triangle_job(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 3, "height": 3},
                "parts": [{"name": "tri", "polygon": [[0, 0], [1.3, 0], [0, 0.9]], "quantity": 6}],
            }
        )
    )
    return job


def test_search_flags_add_a_search_summary_to_the_report(tmp_path):
    job = _triangle_job(tmp_path)
    out = tmp_path / "nest"

    result = run_cli(
        [
            "-j",
            str(job),
            "-o",
            str(out),
            "-R",
            "45",
            "--pair-triangles",
            "--restarts",
            "1",
            "--anneal",
            "3",
            "--seed",
            "7",
        ]
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["search"]["runs"] == 5
    assert len(report["placements"]) == 6
    assert json.loads((tmp_path / "nest_report.json").read_text()) == report


def test_a_plain_run_reports_no_search(tmp_path):
    job = _triangle_job(tmp_path)
    result = run_cli(["-j", str(job), "-o", str(tmp_path / "nest"), "-R", "90", "-q"])
    assert result.returncode == 0, result.stderr
    assert "search" not in json.loads(result.stdout)


def test_negative_restarts_are_refused(tmp_path):
    job = _triangle_job(tmp_path)
    result = run_cli(["-j", str(job), "-o", str(tmp_path / "nest"), "--restarts", "-1"])
    assert result.returncode != 0
    assert "--restarts" in result.stderr


def test_clearance_flags_keep_parts_apart_and_off_the_edges(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 3, "height": 2},
                "parts": [
                    {"name": "sq", "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "quantity": 2}
                ],
            }
        )
    )

    result = run_cli(
        ["-j", str(job), "-o", str(tmp_path / "nest"), "-R", "90", "-q"]
        + ["--spacing", "0.2", "--sheet-margin", "0.1"]
    )

    assert result.returncode == 0, result.stderr
    positions = sorted(tuple(p["position"]) for p in json.loads(result.stdout)["placements"])
    # the first square sits 0.1 in from the corner; the second can't stack
    # above it (0.1 + 1 + 0.2 + 1 + 0.1 = 2.4 > 2), so it goes 0.2 to its right
    assert positions == [(0.1, 0.1), (1.3, 0.1)]


def test_negative_spacing_is_refused(tmp_path):
    job = _triangle_job(tmp_path)
    result = run_cli(["-j", str(job), "-o", str(tmp_path / "nest"), "--spacing", "-1"])
    assert result.returncode != 0
    assert "--spacing must be zero or more" in result.stderr


def test_pair_flag_pairs_other_shapes(tmp_path):
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "sheet": {"width": 6, "height": 4},
                "parts": [
                    {
                        "name": "L",
                        "polygon": [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]],
                        "quantity": 8,
                    }
                ],
            }
        )
    )

    result = run_cli(["-j", str(job), "-o", str(tmp_path / "nest"), "--pair", "-q"])

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["sheets_used"] == 1
    assert {p["part_name"] for p in report["placements"]} == {"L"}
