"""Build revision evidence is independent of runtime environment overrides."""

import json

import pytest

from src import api, build_info


@pytest.mark.parametrize("raw", [b"", b"invalid", b"a" * 40 + b"\n\n", b"\xff", b"A" * 40])
def test_invalid_packaged_revision_is_not_reported(tmp_path, raw):
    marker = tmp_path / "revision"
    marker.write_bytes(raw)
    assert build_info.read_revision(marker) is None


def test_revision_endpoint_reads_packaged_marker_only(tmp_path, monkeypatch):
    marker = tmp_path / "revision"
    monkeypatch.setattr(build_info, "REVISION_FILE", marker)
    monkeypatch.setenv("FLOWOPS_BUILD_REVISION", "b" * 40)
    missing = api.build_revision()
    assert missing.status_code == 503 and json.loads(missing.body)["revision"] is None
    marker.write_text("a" * 40 + "\n")
    found = api.build_revision()
    assert found.status_code == 200
    assert json.loads(found.body) == {"component": "api", "revision": "a" * 40}
    assert found.headers["Cache-Control"] == "no-store"
