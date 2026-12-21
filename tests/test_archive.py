"""The archive of filings (docs/archive_format.md): names, compressed files and the folder of a company. No network."""

import gzip

from finlib.sources import archive
from finlib.sources.archive import ArchiveCompany


ITC = ArchiveCompany("500875", "ITC")


def test_filing_id_drops_the_suffixes():
    assert archive.filing_id("Integrated_Finance_Ind_As_500325_2442026225216_IFIndAs.html") == "Integrated_Finance_Ind_As_500325_2442026225216"
    assert archive.filing_id("Integrated_Finance_Ind_As_500325_2442026225216.xml.gz") == "Integrated_Finance_Ind_As_500325_2442026225216"


def test_folder_name_and_rename_when_the_security_id_changes(tmp_path):
    assert archive.folder_name(ITC) == "ITC_500875"
    (tmp_path / "OLDNAME_500875").mkdir()
    (tmp_path / "OLDNAME_500875" / "standalone_MC2025-2026_a.xml.gz").write_bytes(b"x")
    folder = archive.company_folder(tmp_path, ITC)
    assert folder.name == "ITC_500875" and (folder / "standalone_MC2025-2026_a.xml.gz").exists()


def test_store_compresses_and_held_finds_it(tmp_path):
    folder = archive.company_folder(tmp_path, ITC)
    path = folder / "standalone_MC2025-2026_a.xml.gz"
    archive.store(b"<xbrl/>", path)
    assert gzip.decompress(path.read_bytes()) == b"<xbrl/>" and not list(folder.glob("*.part"))
    assert archive.held(folder) == {("standalone", "a"): path}


def test_archive_check_reports_what_breaks_the_contract(tmp_path, capsys):
    from django.core.management import call_command
    folder = archive.company_folder(tmp_path, ITC)
    archive.store(b"<xbrl/>", folder / "standalone_MC2025-2026_a.xml.gz")
    (folder / "odd.txt").write_text("x")
    (folder / "standalone_MC2024-2025_b.xml.gz").write_bytes(b"")
    (tmp_path / "manifest.csv").write_text("code,basis,filing_id,quarter_code,file,rel_path,status,first_seen,last_checked\n"
                                           "500875,standalone,gone,MC2025-2026,,,have,2026-12-01,2026-12-01\n")
    call_command("archive_check", "--archive", str(tmp_path), "--gz")
    out = capsys.readouterr().out
    assert "1 company folders, 1 filings" in out and "2025-2026: 1 companies" in out
    assert "odd.txt: name does not follow" in out and "b.xml.gz: empty" in out and "gone is 'have' but there is no file" in out
    assert "3 problems" in out
