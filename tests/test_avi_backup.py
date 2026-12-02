import binascii
import hashlib
import io
import json
import stat
import struct
import tarfile

import httpx
import pytest
from conftest import AVI, approve
from fastmcp import Client
from test_avi import OLD, UP, ctrl, results, seg

from vcf_lifecycle import avi_backup
from vcf_lifecycle.client import AviClient
from vcf_lifecycle.config import AviSettings
from vcf_lifecycle.server import build_server

LINK = "/api/configuration/export/download/file-1"
COUNTS = {k: 2 for k in avi_backup.COUNTED}


def encrypted_zip(passphrase, data=b"geo db"):
    """One stored file with ZipCrypto, which Avi uses and zipfile can only read."""
    table = []
    for i in range(256):
        for _ in range(8):
            i = (i >> 1) ^ 0xEDB88320 if i & 1 else i >> 1
        table.append(i)

    def crc(c, b):
        return (c >> 8) ^ table[(c ^ b) & 0xFF]

    keys = [0x12345678, 0x23456789, 0x34567890]

    def update(b):
        keys[0] = crc(keys[0], b)
        keys[1] = ((keys[1] + (keys[0] & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
        keys[2] = crc(keys[2], keys[1] >> 24)

    for b in passphrase.encode():
        update(b)
    check = binascii.crc32(data)
    body = bytearray()
    for b in b"\0" * 11 + bytes([check >> 24]) + data:
        t = keys[2] | 2
        body.append(b ^ (((t * (t ^ 1)) >> 8) & 0xFF))
        update(b)
    common = struct.pack("<HHHHHIIIHH", 20, 1, 0, 0, 33, check, len(body), len(data), 1, 0)
    local = b"PK\3\4" + common + b"f" + bytes(body)
    central = b"PK\1\2" + struct.pack("<H", 20) + common + struct.pack("<HHHII", 0, 0, 0, 0, 0)
    central += b"f"
    end = b"PK\5\6" + struct.pack("<HHHHIIH", 0, 0, 1, 1, len(central), len(local), 0)
    return local + central + end


def make_bundle(passphrase, *, tag=OLD, counts=COUNTS, sha=None, report="Success", drop=()):
    config = json.dumps(
        {"META": {"version": {"Tag": tag}}, **{k: [{}] * n for k, n in counts.items()}}
    ).encode()
    rep = json.dumps({"summary": {"status": report, "error_count": 0}}).encode()
    files = {
        "avi_config.json": config,
        "manifest.yml": f"checksum_sha1: {sha or hashlib.sha1(config).hexdigest()}".encode(),
        "exported_files.zip": encrypted_zip(passphrase),
        "export_file.json": rep,
        "reference_checker.json": rep,
    }
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for name, data in files.items():
            if name not in drop:
                info = tarfile.TarInfo(f"./avi_backup/{name}")
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def dirs(tmp_path):
    return tmp_path / "bundles", tmp_path / "secrets"


@pytest.fixture
def backup(mock, fleet, sddc, dirs):
    """Run avi_backup; returns its answer, the POST route and the download route."""

    async def _run(action="accept", rows=None, runtime=UP, post=None, download=None, live=2,
                   dirs=dirs, **kw):
        mock.get(f"{AVI}/api/upgradestatusinfo").mock(return_value=results(*(rows or [ctrl(), seg()])))
        mock.get(f"{AVI}/api/cluster/runtime").mock(return_value=httpx.Response(200, json=runtime))
        for kind in avi_backup.COUNTED.values():
            mock.get(f"{AVI}/api/{kind}").mock(return_value=httpx.Response(200, json={"count": live}))
        export = mock.post(f"{AVI}/api/configuration/export").mock(
            **(post or {"return_value": httpx.Response(
                200, json={"download_link": f"https://other.test{LINK}", "file_expiry": "x"})})
        )

        def serve(request):
            secret = json.loads(export.calls[0].request.content)["passphrase"]
            return httpx.Response(200, content=make_bundle(kw.pop("wrong", secret), **kw))

        get = mock.get(f"{AVI}{LINK}").mock(side_effect=download or serve)
        avi = AviClient(AviSettings(host=AVI, password="pw", insecure=True,
                                    backup_dir=str(dirs[0]), passphrase_dir=str(dirs[1])))
        server = build_server(fleet, sddc_client=sddc, avi_client=avi)
        async with Client(server, elicitation_handler=approve(action)) as c:
            return (await c.call_tool("avi_backup", {})).content[0].text, export, get

    return _run


def files(folder):
    return sorted(folder.iterdir()) if folder.exists() else []


async def test_verified_backup(backup, dirs):
    out, export, get = await backup()
    assert out.startswith("Avi backup VERIFIED"), out
    req = export.calls[0].request
    assert req.url.params["full_system"] == "true" and req.headers["x-avi-tenant"] == "admin"
    body = json.loads(req.content)
    assert body["bundle_mode"] is True
    # The link named another host; the session stays with the configured controller.
    assert get.calls[0].request.url.host == "avi.test"
    bundle, sha = files(dirs[0])
    (secret,) = files(dirs[1])
    assert secret.read_text() == body["passphrase"]
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert digest in out and sha.read_text() == f"{digest}  {bundle.name}\n"
    assert {stat.S_IMODE(p.stat().st_mode) for p in (bundle, sha, secret)} == {0o600}
    assert {stat.S_IMODE(d.stat().st_mode) for d in dirs} == {0o700}
    assert body["passphrase"] not in out


@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_no_approval_sends_and_writes_nothing(backup, dirs, action):
    out, export, _ = await backup(action)
    assert "Nothing was sent" in out and not export.called
    assert not dirs[0].exists() and not dirs[1].exists()


@pytest.mark.parametrize(
    "kw",
    [
        {"rows": [ctrl("UPGRADE_FSM_IN_PROGRESS"), seg()]},
        {"rows": [seg()]},
        {"runtime": {"cluster_state": {"state": "CLUSTER_DOWN"}, "node_states": []}},
    ],
)
async def test_refusals(backup, dirs, kw):
    out, export, _ = await backup(**kw)
    assert out.startswith("Refused") and not export.called and not dirs[1].exists()


async def test_not_a_superuser_is_refused(mock, backup):
    mock.post(f"{AVI}/login").mock(
        return_value=httpx.Response(200, json={"user": {"is_superuser": False}})
    )
    out, export, _ = await backup()
    assert out.startswith("Refused") and not export.called


@pytest.mark.parametrize("inner", ["", "inner"])
async def test_passphrase_must_not_share_a_folder_with_the_bundle(backup, tmp_path, inner):
    out, export, _ = await backup(dirs=(tmp_path, tmp_path / inner))
    assert "separate folders" in out and not export.called


@pytest.mark.parametrize(
    "kw,problem",
    [
        ({"tag": "32.1.1-1-x"}, "is of version 32.1.1-1-x"),
        ({"live": 3}, "Pool: 2 in the backup, 3 on the controller"),
        ({"sha": "0" * 40}, "checksum"),
        ({"report": "Failed"}, "export_file.json: Failed"),
        ({"drop": ("exported_files.zip",)}, "missing from the bundle: exported_files.zip"),
        ({"wrong": "not-the-passphrase"}, "does not open"),
        ({"download": lambda r: httpx.Response(200, content=b"<html>")}, "cannot be read"),
    ],
)
async def test_not_verified(backup, dirs, kw, problem):
    out, _, _ = await backup(**kw)
    assert out.startswith("Avi backup NOT VERIFIED") and problem in out, out
    assert len(files(dirs[0])) == 2 and len(files(dirs[1])) == 1


async def test_objects_changing_during_the_export_are_fine(tmp_path):
    path = tmp_path / "b"
    path.write_bytes(make_bundle("pw"))
    low, high = ({**COUNTS, "Pool": n} for n in (1, 3))
    assert avi_backup.verify(path, "pw", OLD, high, low)[1] == []
    assert avi_backup.verify(path, "pw", OLD, high, high)[1]


async def test_truncated_bundle_is_not_verified(tmp_path):
    path = tmp_path / "b"
    path.write_bytes(make_bundle("pw")[:-60])
    assert avi_backup.verify(path, "pw", OLD, COUNTS, COUNTS)[1]


@pytest.mark.parametrize(
    "post",
    [
        {"side_effect": lambda r: httpx.Response(400, content=r.content)},
        {"side_effect": httpx.ReadTimeout("slow")},
        {"return_value": httpx.Response(200, json={"META": {}})},
        {"return_value": httpx.Response(200, json={"download_link": f"{AVI}/api/user"})},
        {"return_value": httpx.Response(200, json={"download_link": f"{AVI}{LINK}/../../x"})},
    ],
)
async def test_failed_export_leaks_and_leaves_nothing(backup, dirs, post):
    out, export, get = await backup(post=post)
    assert out.startswith("Avi backup FAILED") and not get.called
    assert len(export.calls) == 1
    assert json.loads(export.calls[0].request.content)["passphrase"][:8] not in out
    assert not files(dirs[0]) and not files(dirs[1])


async def test_failed_download_keeps_no_bundle_or_passphrase(backup, dirs):
    out, _, _ = await backup(download=lambda r: httpx.Response(500))
    assert out.startswith("Avi backup FAILED") and "HTTP 500" in out
    assert not files(dirs[0]) and not files(dirs[1])


async def test_download_logs_in_again_once(backup):
    answers = []

    def serve(request):
        answers.append(1)
        return httpx.Response(401 if len(answers) == 1 else 403)

    out, _, _ = await backup(download=serve)
    assert len(answers) == 2 and "HTTP 403" in out


def test_passphrase_meets_the_avi_rule():
    for _ in range(50):
        p = avi_backup.new_passphrase()
        assert len(p) == 32
        assert any(x.isupper() for x in p) and any(x.islower() for x in p)
        assert any(x.isdigit() for x in p) and any(x in "~^@" for x in p)
