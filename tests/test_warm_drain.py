from nerd_dictation_tray import app


def test_process_ready_for_warm_suspend_idle_with_audio_child(monkeypatch):
    states = {100: "S", 200: "S"}
    comms = {200: "parec"}
    monkeypatch.setattr(app, "_proc_state_letter", lambda pid: states.get(pid, ""))
    monkeypatch.setattr(app, "_proc_children", lambda pid: [200] if pid == 100 else [])
    monkeypatch.setattr(app, "_proc_comm", lambda pid: comms.get(pid, ""))
    assert app.process_ready_for_warm_suspend(100) is True


def test_process_ready_for_warm_suspend_busy_while_typing(monkeypatch):
    states = {100: "S", 200: "S", 201: "S"}
    comms = {200: "parec", 201: "xdotool"}
    monkeypatch.setattr(app, "_proc_state_letter", lambda pid: states.get(pid, ""))
    monkeypatch.setattr(app, "_proc_children", lambda pid: [200, 201] if pid == 100 else [])
    monkeypatch.setattr(app, "_proc_comm", lambda pid: comms.get(pid, ""))
    assert app.process_ready_for_warm_suspend(100) is False


def test_process_ready_for_warm_suspend_busy_while_processing(monkeypatch):
    states = {100: "R", 200: "S"}
    comms = {200: "parec"}
    monkeypatch.setattr(app, "_proc_state_letter", lambda pid: states.get(pid, ""))
    monkeypatch.setattr(app, "_proc_children", lambda pid: [200] if pid == 100 else [])
    monkeypatch.setattr(app, "_proc_comm", lambda pid: comms.get(pid, ""))
    assert app.process_ready_for_warm_suspend(100) is False


def test_process_ready_for_warm_suspend_ignores_zombie_child(monkeypatch):
    states = {100: "S", 200: "S", 201: "Z"}
    comms = {200: "parec", 201: "xdotool"}
    monkeypatch.setattr(app, "_proc_state_letter", lambda pid: states.get(pid, ""))
    monkeypatch.setattr(app, "_proc_children", lambda pid: [200, 201] if pid == 100 else [])
    monkeypatch.setattr(app, "_proc_comm", lambda pid: comms.get(pid, ""))
    assert app.process_ready_for_warm_suspend(100) is True
