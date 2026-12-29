"""Job output is written per board, under its own local directory."""

from __future__ import annotations

from types import SimpleNamespace


def test_each_board_writes_its_job_output_under_its_own_directory(tmp_path, monkeypatch):
    from core import config
    from tools import output

    monkeypatch.undo()  # this test is about the real location
    for board in (".local-a", ".local-b"):
        monkeypatch.setattr(config, "get_settings",
                            lambda b=board: SimpleNamespace(local_dir=str(tmp_path / b)))
        folder = output.write_job_output("acme#1", company="Acme", title="SWE",
                                         jd_text="jd", tex="\\resumeItem{x}")
        assert folder is not None and folder.parent == tmp_path / board / "output"
        assert (folder / "jd.txt").read_text() == "jd"
    assert not (tmp_path / "output").exists()
