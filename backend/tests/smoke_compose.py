"""Exercise the real local Compose stack without a paid provider call."""

import argparse
import json
import os
import subprocess
from http.cookiejar import CookieJar
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

BASE_URL = "http://127.0.0.1:8000"
FIXTURE = Path(__file__).parent / "fixtures/synthetic/screenplay.pdf"
CANARY = "step6-build-isolation-canary"


def _container_metadata(service):
    args = ["docker", "compose", "ps", "-q", service]
    container_id = subprocess.check_output(args, text=True).strip()
    assert container_id, f"Compose service is not running: {service}"
    # Inspect only fields needed for assertions. Keep any environment entries in memory.
    container, = json.loads(subprocess.check_output(["docker", "inspect", container_id]))
    return container


def verify_runtime():
    app = _container_metadata("app")
    parser = _container_metadata("parser")
    scanner = _container_metadata("clamav")
    parser_host = parser["HostConfig"]
    assert parser_host["NetworkMode"] == "none"
    assert parser_host["ReadonlyRootfs"] and "ALL" in parser_host["CapDrop"]
    assert parser["Config"]["User"] == "10001:10001"
    assert "no-new-privileges:true" in parser_host["SecurityOpt"]
    assert all(not entry.startswith(("OPENROUTER_", "LIVE_ANALYSIS_ACCESS_CODE=")) for entry in parser["Config"]["Env"])
    assert not scanner["HostConfig"].get("PortBindings")
    assert any(mount["Type"] == "volume" and mount["RW"] and mount["Destination"] == "/var/lib/artists-equity"
               for mount in app["Mounts"])
    assert any(not mount["RW"] and mount["Destination"] == "/run/pdf-parser" for mount in app["Mounts"])

    check = f"""
import os
import importlib.util
import shutil
from pathlib import Path
from tempfile import TemporaryFile
assert os.geteuid() != 0
assert shutil.which('uv') is None
assert all(importlib.util.find_spec(tool) is None for tool in ('pip', 'setuptools'))
assert os.environ['DETECTION_PROVIDER'] == 'mock'
assert os.environ['OPENROUTER_API_KEY'] == {CANARY!r}, 'Run the runtime smoke with the synthetic canary.'
with TemporaryFile(dir=Path(os.environ['LIVE_ANALYSIS_SPEND_DB']).parent) as file:
    file.write(b'ledger volume writable')
assert all({CANARY.encode()!r} not in path.read_bytes()
           for path in Path('/project/frontend/dist').rglob('*') if path.is_file())
"""
    subprocess.run(["docker", "compose", "exec", "-T", "app", "python", "-c", check], check=True, timeout=15)
    print("Runtime isolation, server-only canary, and writable persistent ledger volume passed.")


def verify_export(client, url, job):
    row = job["rows"][0]
    edited = "Smoke review: confirm the opening"
    request = Request(
        f"{url}/changes/{row['row_id']}", method="PATCH",
        data=json.dumps({
            "expected_revision": job["revision"], "description": edited,
            "reviewed_excerpt": "=1+1", "review_status": "confirmed",
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    with client.open(request, timeout=5) as response:
        saved = json.load(response)["rows"][0]
    assert saved["description"] == edited and saved["original_spans"] == row["original_spans"]
    with client.open(f"{url}/export.xlsx", timeout=5) as response:
        assert response.headers["Cache-Control"] == "no-store"
        with ZipFile(BytesIO(response.read())) as workbook:
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            metadata = ElementTree.fromstring(workbook.read("xl/workbook.xml"))
            assert [sheet.attrib["name"] for sheet in metadata.findall(".//s:sheet", ns)] == ["Camera Changes"]
            sheet = ElementTree.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
            cells = {cell.attrib["r"]: cell.findtext("s:is/s:t", namespaces=ns)
                     for cell in sheet.findall(".//s:c", ns) if cell.attrib.get("t") == "inlineStr"}
            assert [cells[f"{column}1"] for column in "ABCDEFGH"] == [
                "Change #", "PDF Page(s)", "Change Type", "Reviewed Excerpt", "Complete Excerpt",
                "Description", "Scene", "Review Status",
            ]
            assert (cells["D2"], cells["F2"], cells["H2"]) == ("=1+1", edited, "Confirmed")
            assert not sheet.findall(".//s:f", ns)


def main(*, base_url=BASE_URL, expect_scanner_unavailable=False):
    client = build_opener(HTTPCookieProcessor(CookieJar()))
    boundary = uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="screenplay.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode() + FIXTURE.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    with client.open(
        Request(
            base_url + "/api/jobs",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        ),
        timeout=10,
    ) as response:
        assert response.status == 202
        url = base_url + "/api/jobs/" + json.load(response)["job_id"]

    try:
        for protected_url in (url, f"{url}/export.xlsx"):
            try:
                build_opener().open(protected_url, timeout=5).close()
            except HTTPError as error:
                assert error.code == 404, error.code
            else:
                raise AssertionError("An unrelated session could access the upload job or its workbook.")

        deadline = monotonic() + 40
        while monotonic() < deadline:
            with client.open(url, timeout=5) as response:
                job = json.load(response)
            if job["status"] == "failed":
                if expect_scanner_unavailable:
                    assert job["error_code"] == "SCANNER_UNAVAILABLE"
                    assert job["completed"] == 0 and not job["blocks"]
                    print("Scanner unavailable: upload stopped before parsing.")
                    return
                raise AssertionError(f"Upload failed: {job['error_code']}")
            if job["status"] == "completed":
                assert not expect_scanner_unavailable, "Upload completed without a scanner."
                assert sorted({block["page"] for block in job["blocks"]}) == [1, 2]
                assert job["blocks"][0]["original_text"].strip() == "INT. PARKED VAN - MORNING"
                assert job["completed"] == job["total"] == 3
                assert job["detection_source"] == "sample"
                assert len(job["rows"]) == 7
                verify_export(client, url, job)
                print(f"ClamAV, extraction, mock detection, and saved Excel export passed: {len(job['blocks'])} blocks and 7 changes.")
                return
            sleep(0.25)
        raise AssertionError("Upload did not finish within 40 seconds.")
    finally:
        with client.open(Request(url, method="DELETE"), timeout=5) as response:
            assert response.status == 204


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--base-url", default=os.getenv("SMOKE_BASE_URL", BASE_URL))
    cli.add_argument("--verify-runtime", action="store_true")
    cli.add_argument("--expect-scanner-unavailable", action="store_true")
    args = cli.parse_args()
    target = urlsplit(args.base_url)
    if target.scheme != "http" or target.hostname not in {"127.0.0.1", "localhost", "::1"}:
        cli.error("The smoke test targets a local HTTP stack.")
    if args.verify_runtime:
        verify_runtime()
    main(base_url=args.base_url.rstrip("/"), expect_scanner_unavailable=args.expect_scanner_unavailable)
