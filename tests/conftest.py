"""Shared by every test."""

import pytest

from finlib import rules


@pytest.fixture(autouse=True)
def default_rules():
    """The calculation rules are kept for the process (finlib/rules.py): a test that sets them must not change the next one's."""
    yield
    rules.set_rules({})


@pytest.fixture(autouse=True)
def own_archive(settings, tmp_path):
    """The archive of BSE's filings (#57) in the test's own folder: no test reads or writes the real archives/."""
    settings.ARCHIVE_DIR = tmp_path / "archives"
