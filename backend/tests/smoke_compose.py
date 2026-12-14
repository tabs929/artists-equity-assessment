"""Exercise the local Compose stack through the normal PDF upload API."""

import json
from http.cookiejar import CookieJar
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4

BASE_URL = "http://127.0.0.1:8000"
FIXTURE = Path(__file__).parent / "fixtures/synthetic/screenplay.pdf"


def main(*, expect_scanner_unavailable=False):
    client = build_opener(HTTPCookieProcessor(CookieJar()))
    boundary = uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="screenplay.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode() + FIXTURE.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    with client.open(
        Request(
            BASE_URL + "/api/jobs",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        ),
        timeout=10,
    ) as response:
        assert response.status == 202
        url = BASE_URL + "/api/jobs/" + json.load(response)["job_id"]

    try:
        try:
            build_opener().open(url, timeout=5).close()
        except HTTPError as error:
            assert error.code == 404, error.code
        else:
            raise AssertionError("An unrelated session could read the upload job.")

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
                print(f"ClamAV, extraction, and mock detection passed: {len(job['blocks'])} blocks and 7 changes.")
                return
            sleep(0.25)
        raise AssertionError("Upload did not finish within 40 seconds.")
    finally:
        with client.open(Request(url, method="DELETE"), timeout=5) as response:
            assert response.status == 204


if __name__ == "__main__":
    main()
