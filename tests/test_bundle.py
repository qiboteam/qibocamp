"""A report's zip, streamed as it is written, and cut to some of its protocol runs."""

import io
import json
import zipfile

import pytest
from click.testing import CliRunner
from fastapi import HTTPException
from fastapi.testclient import TestClient

from qibocamp import auth
from qibocamp.cli import main
from qibocamp.reports import scanner, send
from qibocamp.reports.bundle import report_entries, stream_zip
from qibocamp.reports.upload import receive_report
from qibocamp.web.api import app, set_report_root

SESSION = "31f49c218040465f9f84127dc9888c1b"
RUNS = ["twpa_frequency_offset-0", "twpa_snr-0", "twpa_noise-0"]


def make_session(root):
    """A session as the Qibocal agent leaves it: three runs and a cached report."""
    session = root / "sessions" / SESSION
    for run in RUNS:
        data = session / "data" / run
        (data / "execution_platform").mkdir(parents=True)
        (data / "action.yml").write_text(f"id: {run.rsplit('-', 1)[0]}\ntargets: [0]\n")
        (data / "data.json").write_text(json.dumps({"run": run}))
        (data / "data.npz").write_bytes(bytes(range(256)) * 64)
        (data / "results.json").write_text("{}")
        (data / "report-0-0.html").write_text("<script>plotly</script>")
        (data / "report-0-0.json").write_text("{}")
        (data / "execution_platform" / "parameters.json").write_text("{}")
    (session / "platform").mkdir()
    (session / "platform" / "parameters.json").write_text("{}")
    (session / "history.json").write_text(json.dumps(RUNS))
    (session / "meta.json").write_text(json.dumps({"platform": "p", "stats": {run: {"acquisition": 1.0} for run in RUNS}}))
    (session / "notes.json").write_text("[]")
    (session / "report").mkdir()
    (session / "report" / "protocols.json").write_text(json.dumps([{"id": run, "name": run} for run in RUNS]))
    (session / "report" / ".live-inputs.json").write_text(json.dumps({run: [] for run in RUNS}))
    return session


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.delenv("QIBOCAMP_AUTH_ENABLED", raising=False)
    root = tmp_path / "reports"
    session = make_session(root)
    set_report_root(root, is_original=True)
    scanner.invalidate_report_cache()
    yield session, TestClient(app)
    auth.set_auth_enabled(None)


def unzip(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        return {info.filename: archive.read(info) for info in archive.infolist()}


def test_the_zip_is_sent_in_large_chunks_as_it_is_written(tmp_path):
    big = tmp_path / "big.html"
    big.write_bytes(b"<p>plot</p>\n" * 400_000)
    png = tmp_path / "plot.png"
    png.write_bytes(bytes(range(256)) * 8192)
    npz = tmp_path / "data.npz"
    npz.write_bytes(bytes(range(256)) * 8192)
    entries = [("r/big.html", big), ("r/plot.png", png), ("r/data.npz", npz), ("r/meta.json", b"{}")]
    chunks = list(stream_zip(entries, chunk_size=1 << 16))
    # Not one chunk a line: a few, each about the size asked.
    assert 3 <= len(chunks) < 200
    assert all(len(chunk) >= 1 << 16 for chunk in chunks[:-1])
    with zipfile.ZipFile(io.BytesIO(b"".join(chunks))) as archive:
        assert archive.read("r/big.html") == big.read_bytes()
        # A picture is stored as it is; Qibocal's uncompressed `.npz` is deflated.
        assert archive.getinfo("r/plot.png").compress_type == zipfile.ZIP_STORED
        assert archive.getinfo("r/data.npz").compress_type == zipfile.ZIP_DEFLATED
        assert archive.getinfo("r/big.html").compress_type == zipfile.ZIP_DEFLATED


def test_a_session_is_cut_to_the_runs_asked(server):
    session, _ = server
    files = dict(report_entries(session, SESSION, ["twpa_frequency_offset-0"]))
    data = {name.split("/")[2] for name in files if name.startswith(f"{SESSION}/data/")}
    assert data == {"twpa_frequency_offset-0"}
    assert f"{SESSION}/platform/parameters.json" in files
    assert json.loads(files[f"{SESSION}/history.json"]) == ["twpa_frequency_offset-0"]
    assert list(json.loads(files[f"{SESSION}/meta.json"])["stats"]) == ["twpa_frequency_offset-0"]
    assert [p["id"] for p in json.loads(files[f"{SESSION}/report/protocols.json"])] == ["twpa_frequency_offset-0"]
    assert list(json.loads(files[f"{SESSION}/report/.live-inputs.json"])) == ["twpa_frequency_offset-0"]


def test_a_run_the_report_has_not_is_refused_before_sending(server):
    session, client = server
    with pytest.raises(HTTPException) as refused:
        report_entries(session, SESSION, ["twpa_frequency_offset-0", "rabi-3"])
    assert refused.value.status_code == 400 and "rabi-3" in refused.value.detail
    answer = client.get(f"/api/reports/sessions/{SESSION}/download/full", params={"protocols": "rabi-3"})
    assert answer.status_code == 400


def test_the_download_of_some_runs_is_a_report_another_server_takes(server, tmp_path):
    _, client = server
    whole = unzip(client.get(f"/api/reports/sessions/{SESSION}/download/full").content)
    assert {name for name in whole if "/data/" in name and name.endswith("action.yml")} == {
        f"{SESSION}/data/{run}/action.yml" for run in RUNS
    }
    answer = client.get(
        f"/api/reports/sessions/{SESSION}/download/full",
        params=[("protocols", "twpa_snr-0"), ("protocols", "twpa_noise-0")],
    )
    assert answer.status_code == 200 and answer.headers["content-type"] == "application/zip"
    part = unzip(answer.content)
    assert {name.split("/")[2] for name in part if "/data/" in name} == {"twpa_snr-0", "twpa_noise-0"}
    archive = tmp_path / "part.zip"
    archive.write_bytes(answer.content)
    landed = receive_report(archive, tmp_path / "elsewhere")
    assert json.loads((landed / "history.json").read_text()) == ["twpa_snr-0", "twpa_noise-0"]


def test_the_command_sends_only_the_runs_asked(server, tmp_path, monkeypatch):
    session, client = server
    destination = tmp_path / "destination"
    destination.mkdir()
    set_report_root(destination, is_original=True)
    scanner.invalidate_report_cache()
    real = send.send_report
    monkeypatch.setattr(send, "send_report", lambda *args, **kwargs: real(*args, **kwargs, transport=client._transport))
    result = CliRunner().invoke(main, ["report", "upload", str(session), "http://testserver", "-p", "twpa_snr-0", "--json"])
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in (destination / SESSION / "data").iterdir()) == ["twpa_snr-0"]
    refused = CliRunner().invoke(main, ["report", "upload", str(session), "http://testserver", "-p", "nope-0"])
    assert refused.exit_code == 1 and "nope-0" in refused.output


def test_a_lean_zip_leaves_out_the_standalone_plot_pages_only(server, tmp_path):
    session, client = server
    (session / "index.html").write_text("<html>the report itself</html>")
    whole = unzip(client.get(f"/api/reports/sessions/{SESSION}/download/full").content)
    lean = unzip(client.get(f"/api/reports/sessions/{SESSION}/download/full", params={"lean": "true"}).content)
    assert {name for name in whole if name.endswith(".html")} - set(lean) == {
        f"{SESSION}/data/{run}/report-0-0.html" for run in RUNS
    }
    assert f"{SESSION}/index.html" in lean and f"{SESSION}/data/twpa_snr-0/report-0-0.json" in lean
    sliced = dict(report_entries(session, SESSION, ["twpa_snr-0"], lean=True))
    assert f"{SESSION}/data/twpa_snr-0/data.npz" in sliced
    assert not any(name.endswith("report-0-0.html") for name in sliced)
    archive = send.zip_report(session, tmp_path / "lean.zip", lean=True)
    with zipfile.ZipFile(archive) as opened:
        assert not any(name.endswith("report-0-0.html") for name in opened.namelist())
