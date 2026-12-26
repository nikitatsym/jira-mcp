"""Attachments between the caller and Jira: over stdio as local files, in a host as links."""

import hashlib
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

import httpx2
import pytest
import uvicorn
from conftest import NO_FILES, URL, Agent, Answer, Jira
from mcp_plinth import FileLinks, use_files
from starlette.applications import Starlette

UPLOAD = ("POST", "/rest/api/3/issue/X-1/attachments")
METADATA = ("GET", "/rest/api/3/attachment/10")
CONTENT = ("GET", "/rest/api/3/attachment/content/10")
BINARY = bytes(range(256)) * 1000
SHA256 = hashlib.sha256(BINARY).hexdigest()


class Transfer(Protocol):
    directory: Path

    def give(self, agent: Agent, name: str, content: bytes) -> dict[str, str]:
        """What to pass to an operation for this file."""

    def take(self, answer: dict[str, Any]) -> bytes: ...


class Local:
    def __init__(self, directory: Path, sources: Path) -> None:
        self.directory = directory
        self._sources = sources

    def give(self, agent: Agent, name: str, content: bytes) -> dict[str, str]:
        path = self._sources / name
        path.write_bytes(content)
        return {"file": path.as_uri()}

    def take(self, answer: dict[str, Any]) -> bytes:
        return Path.from_uri(answer["file"]).read_bytes()


class Links:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def give(self, agent: Agent, name: str, content: bytes) -> dict[str, str]:
        link = agent.call("jira_write", "upload", name=name)
        stored = httpx2.put(link["file"], content=content, auth=("any", link["token"]))
        assert stored.raise_for_status().json()["sha256"] == hashlib.sha256(content).hexdigest()
        return passed_on(link)

    def take(self, answer: dict[str, Any]) -> bytes:
        assert httpx2.get(answer["file"]).status_code == 401
        return httpx2.get(answer["file"], auth=("any", answer["token"])).raise_for_status().content


def passed_on(answer: dict[str, Any]) -> dict[str, str]:
    return {name: answer[name] for name in ("file", "token") if name in answer}


@pytest.fixture
def links(tmp_path: Path) -> Iterator[Links]:
    """Files as in a host, served over HTTP."""
    directory = tmp_path / "links"
    directory.mkdir()
    app = Starlette()
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    # The links need the port before the server runs.
    socket = server.config.bind_socket()
    files = FileLinks(directory, f"http://127.0.0.1:{socket.getsockname()[1]}")
    files.serve_in(app)
    use_files(files)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [socket]})
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.01)
        yield Links(directory)
    finally:
        server.should_exit = True
        thread.join()


@pytest.fixture(params=["local", "links"])
def transfer(request: pytest.FixtureRequest, answered_files: Path, tmp_path: Path) -> Transfer:
    if request.param == "links":
        found: Links = request.getfixturevalue("links")
        return found
    sources = tmp_path / "sources"
    sources.mkdir()
    return Local(answered_files, sources)


class Body(httpx2.SyncByteStream):
    """The content of an answer, piece by piece; tells what was read of it and whether it is closed."""

    def __init__(self, *chunks: bytes | Exception) -> None:
        self.chunks = chunks
        self.read = 0
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            self.read += 1
            yield chunk

    def close(self) -> None:
        self.closed = True


def _attached(request: httpx2.Request) -> tuple[str, bytes]:
    """The headers and the content of the only part of a multipart body."""
    boundary = request.headers["content-type"].partition("multipart/form-data; boundary=")[2]
    start, end = f"--{boundary}\r\n".encode(), f"\r\n--{boundary}--\r\n".encode()
    assert request.content.startswith(start)
    assert request.content.endswith(end)
    headers, _, content = request.content[len(start) : -len(end)].partition(b"\r\n\r\n")
    return headers.decode(), content


def _has(jira: Jira, name: str, content: Answer, size: int = len(BINARY)) -> None:
    jira.on(*METADATA, {"id": 10, "filename": name, "size": size, "content": "https://cdn.example/x"})
    jira.on(*CONTENT, content)


NAMES = ["report.bin", "r\u00e9sum\u00e9 no. 1.pdf"]


@pytest.mark.parametrize("name", NAMES)
def test_a_file_of_the_caller_goes_to_jira_as_it_is(
    jira: Jira, agent: Agent, transfer: Transfer, name: str
) -> None:
    attached = {"id": "10", "filename": name, "size": len(BINARY)}
    jira.on(*UPLOAD, [attached])
    file = transfer.give(agent, name, BINARY)

    [answer] = agent.call("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)

    assert answer == attached
    [request] = jira.requests
    headers, content = _attached(request)
    assert f'form-data; name="file"; filename="{name}"' in headers
    assert hashlib.sha256(content).hexdigest() == SHA256
    assert request.headers["x-atlassian-token"] == "no-check"
    assert request.extensions["timeout"]["read"] == 540


@pytest.mark.parametrize("name", NAMES)
def test_an_attachment_comes_to_the_caller_as_it_is(
    jira: Jira, agent: Agent, transfer: Transfer, name: str
) -> None:
    body = Body(BINARY[:1000], b"", BINARY[1000:])
    _has(jira, name, httpx2.Response(200, stream=body))

    answer = agent.call("jira_read", "DownloadAttachment", attachment_id="10")

    assert (answer["name"], answer["bytes"], answer["sha256"]) == (name, len(BINARY), SHA256)
    assert hashlib.sha256(transfer.take(answer)).hexdigest() == SHA256
    assert hashlib.sha256(transfer.take(answer)).hexdigest() == SHA256, "it can be fetched again"
    assert body.closed
    assert jira.calls == [METADATA, CONTENT]
    assert str(jira.requests[1].url) == f"{URL}{CONTENT[1]}?redirect=false"
    assert jira.requests[1].extensions["timeout"]["read"] == 540


@pytest.mark.parametrize("shown", ["10", 10])
def test_an_id_from_the_answers_fits_the_other_operations(
    jira: Jira, agent: Agent, tmp_path: Path, shown: str | int
) -> None:
    """Jira shows the same id here as a text and there as a number."""
    (tmp_path / "a.bin").write_bytes(BINARY)
    attached = {"id": shown, "filename": "a.bin", "size": len(BINARY)}
    jira.on(*UPLOAD, [attached])
    jira.on("GET", "/rest/api/3/issue/X-1", {"fields": {"attachment": [attached]}})
    _has(jira, "a.bin", lambda _: httpx2.Response(200, content=BINARY))
    jira.on("DELETE", METADATA[1], httpx2.Response(204))
    file = {"file": (tmp_path / "a.bin").as_uri()}

    uploaded = agent.call("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)
    listed = agent.call("jira_read", "ListAttachments", issue_key="X-1")

    for [row] in (uploaded, listed):
        assert agent.call("jira_read", "GetAttachment", attachment_id=row["id"])["id"] == 10
        assert agent.call("jira_read", "DownloadAttachment", attachment_id=row["id"])["sha256"] == SHA256
        assert agent.call("jira_delete", "DeleteAttachment", attachment_id=row["id"]) == {"status": "ok"}
    text = agent.refusal("jira_read", "GetAttachment", attachment_id=10)
    assert "attachment_id - Input should be a valid string (got 10)" in text
    assert 'always a text: "10001"' in agent.text("jira_read", "help", {"search": "GetAttachment"})


@pytest.mark.parametrize(
    ("answer", "refused", "why"),
    [
        ([{"id": 10, "filename": "b.bin", "size": 3}], True, "with the id 10 as 'b.bin' with 3 bytes, but it is 'a.bin'"),
        ([{"id": "10", "filename": "a.bin", "size": 2}], True, "as 'a.bin' with 2 bytes, but it is 'a.bin' with 3 bytes"),
        ([{"id": None, "filename": "a.bin", "size": 3}], False, "the answer has no id"),
        ([{"id": True, "filename": "a.bin", "size": 3}], False, "the answer has no id"),
        ([], False, "the answer has 0 rows and not one attachment"),
        ([{}, {}], False, "the answer has 2 rows and not one attachment"),
        (["a.bin"], False, "the answer has 1 rows and not one attachment"),
    ],
)
def test_an_upload_that_jira_shows_otherwise_is_an_error(
    jira: Jira, agent: Agent, tmp_path: Path, answer: Any, refused: bool, why: str
) -> None:
    (tmp_path / "a.bin").write_bytes(b"abc")
    file = {"file": (tmp_path / "a.bin").as_uri()}
    jira.on(*UPLOAD, answer)

    call = agent.refusal if refused else agent.crash
    text = call("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)

    assert why in text
    assert "do not repeat it before you look: jira_read(operation=\"ListAttachments\"" in text
    assert jira.calls == [UPLOAD]


def test_a_downloaded_file_can_be_attached_to_another_issue(
    jira: Jira, agent: Agent, transfer: Transfer
) -> None:
    _has(jira, "a.bin", httpx2.Response(200, content=BINARY))
    jira.on(*UPLOAD, [{"id": "11", "filename": "a.bin", "size": len(BINARY)}])

    file = passed_on(agent.call("jira_read", "DownloadAttachment", attachment_id="10"))
    agent.call("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)

    headers, content = _attached(jira.requests[-1])
    assert 'filename="a.bin"' in headers
    assert hashlib.sha256(content).hexdigest() == SHA256


@pytest.mark.parametrize("name", ["../../etc/passwd", "a/b\\c\n.txt", "", "..", "a" * 500])
def test_the_name_that_jira_gives_does_not_lead_out_of_the_directory(
    jira: Jira, agent: Agent, answered_files: Path, name: str
) -> None:
    _has(jira, name, httpx2.Response(200, content=BINARY))

    answer = agent.call("jira_read", "DownloadAttachment", attachment_id="10")

    path = Path.from_uri(answer["file"]).resolve()
    assert path.parent.parent == answered_files.resolve()
    assert path.read_bytes() == BINARY


LOST = httpx2.RemoteProtocolError("peer closed connection")


@pytest.mark.parametrize(
    ("status", "headers", "body", "refused", "why"),
    [
        (403, {}, Body(b"no permission"), True, f"API 403 GET {CONTENT[1]}: no permission"),
        (303, {"location": "https://cdn.example/x?sig=1"}, Body(b"moved"), True, "API 303 GET"),
        (303, {}, Body(b"moved"), True, "API 303 GET"),
        (204, {}, Body(), False, "expected the whole file with status 200"),
        (206, {}, Body(BINARY), False, "expected the whole file with status 200"),
        (200, {}, Body(BINARY[:-1]), False, f"got {len(BINARY) - 1} of the {len(BINARY)} bytes"),
        (200, {}, Body(), False, f"got 0 of the {len(BINARY)} bytes"),
        (200, {}, Body(BINARY, b"1", b"2", b"3"), False, f"more than the {len(BINARY)} bytes"),
        (200, {}, Body(BINARY[:1000], LOST), True, "RemoteProtocolError: peer closed connection"),
    ],
    ids=["403", "303", "303-bare", "204", "206", "short", "empty", "long", "breaks-off"],
)
def test_what_is_not_the_whole_file_is_an_error_and_leaves_nothing(
    jira: Jira,
    agent: Agent,
    transfer: Transfer,
    status: int,
    headers: dict[str, str],
    body: Body,
    refused: bool,
    why: str,
) -> None:
    _has(jira, "a.bin", lambda _: httpx2.Response(status, headers=headers, stream=body))
    before = sorted(transfer.directory.rglob("*"))
    body.read, body.closed = 0, False

    call = agent.refusal if refused else agent.crash
    text = call("jira_read", "DownloadAttachment", attachment_id="10")

    assert why in text
    assert sorted(transfer.directory.rglob("*")) == before
    assert body.closed
    assert body.read <= 2, "nothing is read after the first byte too many"
    assert jira.calls == [METADATA, CONTENT], "nobody but Jira is asked"


@pytest.mark.parametrize(
    "metadata", [{}, {"filename": None, "size": 1}, {"filename": "a", "size": "1"}, {"filename": "a", "size": True}]
)
def test_an_attachment_without_a_name_or_a_size_is_not_fetched(
    jira: Jira, agent: Agent, metadata: dict[str, Any]
) -> None:
    jira.on(*METADATA, metadata)
    agent.crash("jira_read", "DownloadAttachment", attachment_id="10")
    assert jira.calls == [METADATA]


def test_a_link_of_another_place_or_without_its_token_is_refused(
    jira: Jira, agent: Agent, links: Links
) -> None:
    given = links.give(agent, "a.bin", BINARY)
    for file in (
        {"file": given["file"]},
        {**given, "token": "wrong"},
        {**given, "file": "https://elsewhere.example/files/1/a.bin"},
        {"file": "file:///etc/passwd"},
        {"file": "file:///etc/passwd", "token": given["token"]},
    ):
        agent.refusal("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)
    assert jira.requests == []


def test_a_file_that_is_not_there_is_refused(jira: Jira, agent: Agent, tmp_path: Path) -> None:
    file = {"file": (tmp_path / "none").as_uri()}
    text = agent.refusal("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)
    assert "There is no file" in text
    assert jira.requests == []


def test_a_server_without_files_refuses_them_both_ways(
    jira: Jira, agent: Agent, tmp_path: Path
) -> None:
    """As with --http: the caller is on another machine, and nothing carries the files."""
    use_files(NO_FILES)
    (tmp_path / "a.bin").write_bytes(BINARY)
    file = {"file": (tmp_path / "a.bin").as_uri()}

    text = agent.refusal("jira_write", "UploadAttachment", issue_key="X-1", attachment=file)
    assert "no file is accepted" in text
    assert "upload" not in agent.call("jira_write", "schema")["operations"]
    assert jira.requests == []

    body = Body(BINARY)
    _has(jira, "a.bin", httpx2.Response(200, stream=body))
    text = agent.refusal("jira_read", "DownloadAttachment", attachment_id="10")
    assert "cannot return a file" in text
    assert body.closed
