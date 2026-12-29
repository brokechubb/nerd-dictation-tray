import pytest

from nerd_dictation_tray import app


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--begin"], "begin"),
        (["--resume"], "begin"),
        (["--end"], "end"),
        (["--suspend"], "end"),
        (["--toggle"], "toggle"),
        (["--status"], "status"),
        (["--exit"], "exit"),
        (["--list-mics"], None),
        (["--test-mic"], None),
        ([], None),
    ],
)
def test_cli_command_mapping(argv, expected):
    parser = app.build_arg_parser()
    args = parser.parse_args(argv)
    assert app._cli_command_from_args(args) == expected


def test_cli_rejects_multiple_commands():
    parser = app.build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--begin", "--end"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--list-mics", "--status"])


def test_cli_audio_diagnostics_arguments():
    parser = app.build_arg_parser()
    args = parser.parse_args(["--list-mics"])
    assert args.list_mics is True
    args = parser.parse_args(["--test-mic"])
    assert args.test_mic == 3.0
    args = parser.parse_args(["--test-mic", "5"])
    assert args.test_mic == 5.0


def test_cli_version():
    parser = app.build_arg_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--version"])
    assert exc.value.code == 0


def test_send_ipc_command_returns_none_when_not_running(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "IPC_SOCKET_PATH", tmp_path / "missing.sock")
    assert app.send_ipc_command("status") is None
