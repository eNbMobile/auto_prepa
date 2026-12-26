import pytest

import journal_runs


@pytest.fixture(autouse=True)
def _journaux_isoles(monkeypatch, tmp_path_factory):
    """Aucun test n'écrit dans les journaux à déposer sur Drive."""
    monkeypatch.setattr(journal_runs, "DOSSIER_TAMPONS", str(tmp_path_factory.mktemp("journaux")))
    monkeypatch.setattr(journal_runs, "PAUSE_CONFIRMATION_S", 0)
