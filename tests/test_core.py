import pytest

from ghosthands.protocol import ActionError, describe, parse_action
from ghosthands.redact import redact_observation
from ghosthands.safety import Mode, classify, needs_approval


def test_parse_valid_and_wrapped():
    assert parse_action('{"action":"click","target":"e3"}')["target"] == "e3"
    a = parse_action('Sure! ```json\n{"action": "type_text", "text": "hi"}\n``` done')
    assert a["action"] == "type_text"
    assert parse_action('{"action":"wait","seconds":99}')["seconds"] == 10


@pytest.mark.parametrize("raw", ["no json here", '{"action":"fly"}', '{"action":"click"}',
                                 '{"action":"type_text"}', '{"action":"key_combo","keys":[]}'])
def test_parse_invalid(raw):
    with pytest.raises(ActionError):
        parse_action(raw)


def test_describe_never_includes_typed_text():
    assert "secret" not in describe({"action": "type_text", "text": "secret"})


def test_redaction_strips_field_contents():
    obs = {"ui_tree": [
        {"id": "e1", "role": "edit", "name": "Password", "editable": True, "is_password": True, "value": "hunter2"},
        {"id": "e2", "role": "edit", "name": "Message", "editable": True, "value": "private note"},
        {"id": "e3", "role": "text", "name": "API key", "value": "sk-123"},
        {"id": "e4", "role": "text", "name": "Display", "value": "84"},
    ]}
    out = redact_observation(obs)
    flat = str(out)
    assert "hunter2" not in flat and "private note" not in flat and "sk-123" not in flat
    assert out["ui_tree"][3]["value"] == "84"


@pytest.mark.parametrize("name,risk", [("Send", "high"), ("Delete history", "high"), ("Buy now", "high"),
                                       ("7", "low"), ("Settings", "low")])
def test_classify_clicks(name, risk):
    assert classify({"action": "click", "target": "e1"}, {"name": name, "role": "button"})[0] == risk


def test_classify_other():
    assert classify({"action": "run_shell", "command": "ls"}, None)[0] == "high"
    assert classify({"action": "type_text", "text": "x"}, {"name": "Password", "is_password": True})[0] == "high"
    assert classify({"action": "key_combo", "keys": ["cmd", "Enter"]}, None)[0] == "high"
    assert classify({"action": "click", "target": "e1", "risk": "high"}, {"name": "OK"})[0] == "high"


def test_needs_approval_modes():
    click = {"action": "click"}
    shell = {"action": "run_shell"}
    assert needs_approval(Mode.EVERY, "low", click)
    assert not needs_approval(Mode.RISKY, "low", click) and needs_approval(Mode.RISKY, "high", click)
    assert not needs_approval(Mode.NEVER, "high", click) and needs_approval(Mode.NEVER, "low", shell)
    assert not needs_approval(Mode.DRY_RUN, "high", shell)
