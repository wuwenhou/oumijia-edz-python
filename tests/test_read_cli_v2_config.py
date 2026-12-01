from pathlib import Path
import pytest
from edzbot.read_cli_v2 import configuration, session_path
from edzbot.state_v2 import StateError


def test_two_reader_credentials_and_sessions(monkeypatch,tmp_path):
    monkeypatch.setenv("DATA_DIR",str(tmp_path))
    for slot in (1,2):
        monkeypatch.setenv(f"API_ID_{slot}",str(100+slot))
        monkeypatch.setenv(f"API_HASH_{slot}",f"test-hash-{slot}")
        assert configuration(slot)==(tmp_path,100+slot,f"test-hash-{slot}")
    assert session_path(tmp_path,1)==tmp_path/"reader-v2"
    assert session_path(tmp_path,2)==tmp_path/"reader-v2-2"


@pytest.mark.parametrize("slot",[0,3,True])
def test_invalid_reader_slot(slot,tmp_path):
    with pytest.raises(ValueError):
        configuration(slot)
    with pytest.raises(ValueError):
        session_path(tmp_path,slot)


def test_second_reader_must_have_explicit_credentials(monkeypatch,tmp_path):
    monkeypatch.setenv("DATA_DIR",str(tmp_path))
    monkeypatch.setenv("API_ID_1","101")
    monkeypatch.setenv("API_HASH_1","test-hash")
    monkeypatch.delenv("API_ID_2",raising=False)
    monkeypatch.delenv("API_HASH_2",raising=False)
    with pytest.raises(ValueError,match="API_ID_2 and API_HASH_2"):
        configuration(2)


def test_second_session_symlink_rejected(tmp_path):
    (tmp_path/"reader-v2-2.session").symlink_to(tmp_path/"reader-v2.session")
    with pytest.raises(StateError,match="Unsafe session path"):
        session_path(tmp_path,2)
