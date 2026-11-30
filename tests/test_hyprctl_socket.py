"""hyprctl over Hyprland's request socket, against a stand-in for it.

The stand-in listens in the abstract socket namespace, so it needs no
directory and no path-length budget, and it is never the live compositor:
conftest points hyprctl._socket_path at nothing, and these tests point it
at the stand-in.
"""

import os
import socket
import threading
import uuid
from types import SimpleNamespace

import pytest

from hypruse import hyprctl, journal

# bound at import time: conftest stubs the module attributes
from hypruse.hyprctl import _socket_path as real_socket_path  # noqa: E402
from hypruse.hyprctl import batch_query as real_batch_query  # noqa: E402
from hypruse.hyprctl import query as real_query  # noqa: E402

NEVER = object()  # an answer that never comes


class FakeHyprland:
    """Answers each connection with answer(request) and keeps every request.
    It reads until the client ends its side of the connection, as hypruse
    must: Hyprland 0.56 and older read until the client stops writing."""

    def __init__(self, answer):
        self.answer = answer
        self.requests: list[str] = []
        self.address = f"\0hypruse-test-{uuid.uuid4().hex}"
        self._done = threading.Event()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(self.address)
        self._sock.listen(8)
        self._sock.settimeout(0.05)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._done.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                data = b""
                while chunk := conn.recv(65536):
                    data += chunk
                request = data.decode()
                self.requests.append(request)
                reply = self.answer(request)
                if reply is NEVER:
                    self._done.wait(10)
                    continue
                conn.sendall(reply if isinstance(reply, bytes) else reply.encode())

    def close(self):
        self._done.set()
        self._thread.join(2)
        self._sock.close()


@pytest.fixture
def hypr(monkeypatch):
    """start(answer) runs a stand-in Hyprland and points _run at it."""
    fakes = []

    def start(answer):
        fake = FakeHyprland(answer)
        fakes.append(fake)
        monkeypatch.setattr(hyprctl, "_socket_path", lambda: fake.address)
        return fake

    yield start
    for fake in fakes:
        fake.close()


@pytest.fixture
def no_binary(monkeypatch):
    """Starting the hyprctl binary fails the test."""

    def fail(argv, **kwargs):
        raise AssertionError(f"the hyprctl binary was run: {argv}")

    monkeypatch.setattr(hyprctl.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(hyprctl.subprocess, "run", fail)


@pytest.fixture
def binary(monkeypatch):
    """The hyprctl binary is 'installed'. Each call's argv is kept, and it
    prints `out`, Hyprland's reply, as the binary would."""
    seen = SimpleNamespace(argv=[], out="ok")

    def record(cmd, **kwargs):
        seen.argv.append(cmd)
        return SimpleNamespace(returncode=0, stdout=seen.out + "\n", stderr="")

    monkeypatch.setattr(hyprctl.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(hyprctl.subprocess, "run", record)
    return seen


def _all_ok(request):
    return "\n\n\n".join(["ok"] * request.count("dispatch "))


# --- the wire -------------------------------------------------------------------


def test_a_query_is_written_as_hyprctl_writes_it(hypr, no_binary):
    fake = hypr(lambda rq: '[{"address": "0xa"}]')
    assert real_query("clients") == [{"address": "0xa"}]
    assert fake.requests == ["j/clients"]


def test_a_query_with_arguments_keeps_them(hypr, no_binary):
    fake = hypr(lambda rq: '{"int": 1}')
    assert real_query("getoption misc:focus_on_activate") == {"int": 1}
    assert fake.requests == ["j/getoption misc:focus_on_activate"]


def test_a_dispatch_keeps_its_words_after_a_bare_slash(hypr, no_binary):
    fake = hypr(lambda rq: "ok")
    assert hyprctl._run("dispatch", "exec", "foot -e htop") == "ok"
    assert fake.requests == ["/dispatch exec foot -e htop"]


def test_a_batch_is_the_one_request_that_starts_with_the_token(hypr, no_binary):
    fake = hypr(lambda rq: '[{"id": 0}]\n\n\n[]')
    assert real_batch_query(["monitors", "clients"]) == [[{"id": 0}], []]
    assert fake.requests == ["[[BATCH]]j/monitors ; j/clients"]


def test_an_error_reply_fails_as_hyprctls_exit_status_does(hypr, no_binary):
    hypr(lambda rq: "error: no such window\n")
    with pytest.raises(hyprctl.HyprctlError, match="closewindow address:0xa: error: no such"):
        hyprctl._run("dispatch", "closewindow", "address:0xa")


def test_a_batch_returns_every_answer_even_an_error(hypr, no_binary):
    # hyprctl through 0.57.2 exits 0 on any batch; its caller reads each answer
    hypr(lambda rq: "error: gone\n\n\nok")
    assert hyprctl._run("--batch", "dispatch a ; dispatch b") == "error: gone\n\n\nok"


def test_a_title_that_is_not_utf8_does_not_make_the_desktop_unreadable(hypr, no_binary):
    hypr(lambda rq: b'[{"title": "caf\xe9"}]')
    assert real_query("clients") == [{"title": "caf�"}]


# --- routes ---------------------------------------------------------------------


def test_without_a_socket_the_binary_runs(binary):
    # conftest's default: _socket_path finds nothing
    assert hyprctl._run("-j", "version") == "ok"
    assert binary.argv == [["hyprctl", "-j", "version"]]


def test_a_socket_nobody_answers_falls_back_before_anything_was_sent(monkeypatch, binary):
    monkeypatch.setattr(hyprctl, "_socket_path", lambda: f"\0hypruse-test-{uuid.uuid4().hex}")
    assert hyprctl._run("dispatch", "workspace", "3") == "ok"
    assert binary.argv == [["hyprctl", "dispatch", "workspace", "3"]]


def test_a_request_that_was_sent_never_goes_again_through_the_binary(
    hypr, no_binary, monkeypatch
):
    # a dispatch that timed out may still have run, and a second copy could act twice
    monkeypatch.setattr(hyprctl, "_TIMEOUT_S", 0.2)
    fake = hypr(lambda rq: NEVER)
    with pytest.raises(hyprctl.HyprctlError, match="timed out"):
        hyprctl._run("dispatch", "workspace", "3")
    assert fake.requests == ["/dispatch workspace 3"]


def test_socket_path_is_where_hyprctl_looks(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # a short relative runtime dir, however long tmp_path is
    monkeypatch.setenv("XDG_RUNTIME_DIR", "rt")
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "sig")
    assert real_socket_path() is None  # no socket file: the binary's turn
    (tmp_path / "rt" / "hypr" / "sig").mkdir(parents=True)
    (tmp_path / "rt" / "hypr" / "sig" / ".socket.sock").touch()
    assert real_socket_path() == os.path.join("rt", "hypr", "sig", ".socket.sock")

    long_rt = "rt/" + "a" * 100  # past the 107 bytes a unix socket path may hold
    (tmp_path / long_rt / "hypr" / "sig").mkdir(parents=True)
    (tmp_path / long_rt / "hypr" / "sig" / ".socket.sock").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", long_rt)
    assert real_socket_path() is None

    monkeypatch.setenv("XDG_RUNTIME_DIR", "rt")
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE")
    assert real_socket_path() is None


# --- refused on every route -----------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ("dispatch", "exec", "foot /--batch;dispatch exec true"),
        ("notify", "-1", "100", "0", "/--batch"),
    ],
)
def test_the_batch_token_is_refused_on_the_socket_too(hypr, no_binary, args):
    # inert on the socket, but the binary is the fallback, and a request must
    # not be taken on one route and refused on the other
    fake = hypr(lambda rq: "ok")
    with pytest.raises(hyprctl.HyprctlError, match="refusing"):
        hyprctl._run(*args)
    assert fake.requests == []


def test_a_nul_byte_is_refused_before_any_route(hypr, no_binary):
    # Hyprland 0.56 reads a request as a C string and would cut it there
    fake = hypr(lambda rq: "ok")
    with pytest.raises(hyprctl.HyprctlError, match="NUL"):
        hyprctl._run("dispatch", "exec", "true\0rm -rf ~")
    assert fake.requests == []


def test_only_hypruses_own_command_words_are_sent(hypr, no_binary):
    # Hyprland 0.56 and older batch a request whose command starts with [[BATCH]]
    fake = hypr(lambda rq: "ok")
    with pytest.raises(hyprctl.HyprctlError, match="not a command"):
        hyprctl._run("[[BATCH]]dispatch", "exec", "true")
    assert fake.requests == []


@pytest.mark.parametrize("bad", [";", "[", "]", "\\"])
def test_a_batched_command_cannot_hold_what_splits_a_batch(hypr, no_binary, bad):
    fake = hypr(lambda rq: "ok")
    with pytest.raises(hyprctl.HyprctlError, match="batched"):
        hyprctl.send_shortcuts([("", f"a{bad}b")], "0xa")
    assert fake.requests == []


# --- background keys --------------------------------------------------------------


def test_keys_go_as_one_batch_request_per_keys_per_batch(hypr, no_binary):
    per = hyprctl.KEYS_PER_BATCH
    fake = hypr(_all_ok)
    hyprctl.send_shortcuts([("SHIFT", "a")] * (2 * per + 2), "0xa")
    assert [rq.count("dispatch ") for rq in fake.requests] == [per, per, 2]
    one = "dispatch sendshortcut SHIFT, a, address:0xa"
    assert fake.requests[2] == f"[[BATCH]]{one} ; {one}"


def test_keys_in_a_lua_session_are_lua_dispatches(hypr, no_binary, monkeypatch):
    monkeypatch.setattr(hyprctl, "_provider", hyprctl.LUA)
    fake = hypr(_all_ok)
    hyprctl.send_shortcuts([("CTRL", "s")], "0xa")
    assert fake.requests == [
        '[[BATCH]]dispatch hl.dsp.send_shortcut({ mods = "CTRL", key = "s", '
        'window = "address:0xa" })'
    ]


def test_keys_with_no_window_go_to_the_keyboard_focus_on_lua(hypr, no_binary, monkeypatch):
    # no window named, Hyprland's Actions::pass moves no focus and hands
    # the key to whatever surface has the keyboard, past the bind manager
    monkeypatch.setattr(hyprctl, "_provider", hyprctl.LUA)
    fake = hypr(_all_ok)
    hyprctl.send_shortcuts([("CTRL", "l")], "")
    assert fake.requests == ['[[BATCH]]dispatch hl.dsp.send_shortcut({ mods = "CTRL", key = "l" })']


def test_a_hyprland_conf_key_with_no_window_is_never_sent(hypr, no_binary):
    # Hyprland 0.56 splits `CTRL, l,` with CVarList2(args, 3), which keeps
    # no empty argument after the last comma, and refuses the two it gets
    # ("sendshortcut: invalid args"); the caller names the focused window
    fake = hypr(_all_ok)
    with pytest.raises(ValueError, match="window"):
        hyprctl.send_shortcuts([("CTRL", "l")], "")
    assert fake.requests == []


def test_without_a_socket_keys_still_go_as_one_batch(binary):
    binary.out = "ok\n\n\nok"
    hyprctl.send_shortcuts([("", "q"), ("SHIFT", "w")], "0xa")
    assert binary.argv == [[
        "hyprctl", "--batch",
        "dispatch sendshortcut , q, address:0xa ; dispatch sendshortcut SHIFT, w, address:0xa",
    ]]


def test_a_refused_key_stops_the_count_where_hyprland_stopped(hypr, no_binary):
    per = hyprctl.KEYS_PER_BATCH
    answers = iter([
        _all_ok,  # the whole first batch
        lambda rq: "ok\n\n\nok\n\n\n" + "\n\n\n".join(["error: window not found"] * 4),
    ])
    fake = hypr(lambda rq: next(answers)(rq))
    with pytest.raises(hyprctl.KeysUnconfirmed) as err:
        hyprctl.send_shortcuts([("", "F13")] * (per + 6), "0xa")
    assert (err.value.confirmed, err.value.unsure) == (per + 2, 0)
    assert len(fake.requests) == 2  # nothing sent after the refusal
    assert "F13" not in str(err.value)  # keys spell out typed text


def test_an_ok_after_a_refusal_leaves_the_rest_unsure(hypr, no_binary):
    hypr(lambda rq: "ok\n\n\nerror: busy\n\n\nok")
    with pytest.raises(hyprctl.KeysUnconfirmed) as err:
        hyprctl.send_shortcuts([("", "q")] * 3, "0xa")
    assert (err.value.confirmed, err.value.unsure) == (1, 2)


def test_a_short_answer_leaves_the_rest_of_the_batch_unsure(hypr, no_binary):
    hypr(lambda rq: "ok")  # one answer for three keys: the connection ended early
    with pytest.raises(hyprctl.KeysUnconfirmed) as err:
        hyprctl.send_shortcuts([("", "q")] * 3, "0xa")
    assert (err.value.confirmed, err.value.unsure) == (1, 2)


def test_keys_that_timed_out_may_all_have_landed(hypr, no_binary, monkeypatch):
    monkeypatch.setattr(hyprctl, "_TIMEOUT_S", 0.2)
    fake = hypr(lambda rq: NEVER)
    with pytest.raises(hyprctl.KeysUnconfirmed) as err:
        hyprctl.send_shortcuts([("", "F13")] * 3, "0xa")
    assert (err.value.confirmed, err.value.unsure) == (0, 3)
    assert "F13" not in str(err.value)  # the timeout message held the request
    assert len(fake.requests) == 1


def test_keys_switch_language_once_when_the_session_changed_manager(hypr, no_binary):
    def answer(rq):
        if rq == "j/status":
            return '{"configProvider": "lua"}'
        if "sendshortcut" in rq:  # the legacy string, on a Lua compositor
            return "\n\n\n".join(["error: syntax"] * rq.count("dispatch "))
        return _all_ok(rq)

    fake = hypr(answer)
    hyprctl.send_shortcuts([("", "q"), ("", "w")], "0xa")
    assert fake.requests[1] == "j/status"
    assert len(fake.requests) == 3 and "hl.dsp.send_shortcut" in fake.requests[2]
    assert hyprctl.provider() == hyprctl.LUA


def test_a_dry_run_sends_no_keys(hypr, no_binary, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    fake = hypr(_all_ok)
    with pytest.raises(journal.DryRunError):
        hyprctl.send_shortcuts([("", "q")], "0xa")
    assert fake.requests == []


def test_both_senders_say_an_xwayland_target_must_be_the_focused_window():
    # keyboard sends to a focused XWayland window through send_shortcuts,
    # so neither sender may tell its caller to refuse every XWayland target
    for sender in (hyprctl.send_shortcut, hyprctl.send_shortcuts):
        doc = " ".join((sender.__doc__ or "").split())
        assert "refuse an XWayland target" not in doc, sender.__name__
        assert "XWayland window that is itself focused" in doc, sender.__name__
