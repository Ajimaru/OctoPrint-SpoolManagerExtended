"""CSV export of spools and the import that reads it back, including its error reports."""

import datetime
from unittest import mock

import pytest

from octoprint_SpoolManagerExtended.common import CSVExportImporter
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


def write_csv(path, spools):
    path.write_text("".join(CSVExportImporter.transform2CSV(spools)), encoding="utf-8")
    return str(path)


def parse(path, delete=False):
    errors = []
    logger = mock.Mock()
    spools = CSVExportImporter.parseCSV(
        str(path), lambda lineNumber: None, errors, logger, deleteAfterParsing=delete
    )
    return spools, errors, logger


def test_exported_sample_spool_reads_back(tmp_path):
    sample = CSVExportImporter.createSampleSpoolModel()

    (spool,), errors, _ = parse(write_csv(tmp_path / "spools.csv", [sample]))

    assert errors == []
    assert spool.displayName == "Sample Spool #1"
    assert spool.color == "#ff0000"
    assert (spool.vendor, spool.material, spool.code) == (
        "The Spool Company",
        "PETG",
        "X000SKGR05",
    )
    assert (spool.density, spool.diameter, spool.diameterTolerance) == (1.27, 1.75, 0.2)
    assert (spool.flowRateCompensation, spool.temperature) == (110, 182)
    assert (spool.totalWeight, spool.spoolWeight, spool.usedWeight) == (
        1000.0,
        12.3,
        123.4,
    )
    assert (spool.totalLength, spool.usedLength, spool.cost) == (1321, 234, 12.3)
    assert spool.firstUse == datetime.datetime(2020, 3, 2, 10, 33)
    assert spool.noteText == "Very cheap spool!"


def test_header_only_file_imports_nothing(tmp_path):
    spools, errors, _ = parse(write_csv(tmp_path / "spools.csv", None))

    assert (spools, errors) == ([], [])


def test_date_only_values_and_numbers_are_parsed(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text(
        '"Spool Name","Purchased on [dd.mm.yyyy]","Drying Temperature [C]","Drying Time '
        '[h]",'
        '"TD [mm]","Offset Temperature [C]","Offset Bed Temperature [C]",'
        '"Offset Enclosure Temperature [C]","Bed Temperature [C]",'
        '"Enclosure Temperature [C]","Color Code [hex]"\n'
        '"Dry PLA","01.02.2020","55","8","1.5","5","-5","2","60","30","#ABCDEF"\n',
        encoding="utf-8",
    )

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert spool.purchasedOn == datetime.datetime(2020, 2, 1)
    assert (spool.dryingTemperature, spool.dryingTime, spool.td) == (55, 8, 1.5)
    assert (
        spool.offsetTemperature,
        spool.offsetBedTemperature,
        spool.offsetEnclosureTemperature,
    ) == (5, -5, 2)
    assert (spool.bedTemperature, spool.enclosureTemperature) == (60, 30)
    assert spool.color == "#abcdef"


def test_unknown_files_are_rejected(tmp_path):
    # e.g. the inventory report: not a single column the import knows
    path = tmp_path / "report.csv"
    path.write_text('"Color","Remaining"\n"Red","750 g"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert "does not look like a SpoolManager export" in errors[0]


def test_missing_mandatory_column(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Vendor","Material"\n"Acme","PLA"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert errors[0].startswith("Mandatory column is missing!")
    assert "Spool Name" in errors[0]


def test_missing_mandatory_value(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Vendor"\n"","Acme"\n')

    spools, errors, logger = parse(path)

    assert spools == []
    assert errors == ["[2] Mandatory value for column 'Spool Name' is missing!"]
    logger.error.assert_called_once()


def test_bad_numbers_are_reported_escaped(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Density [g/cm3]"\n"Broken","<b>heavy</b>"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert "Error parsing value" in errors[0]
    assert "&lt;b&gt;heavy&lt;/b&gt;" in errors[0]
    assert "<b>" not in errors[0]


def test_unreadable_file_is_reported(tmp_path):
    spools, errors, logger = parse(tmp_path)

    assert spools == []
    assert errors[0].startswith("CSV Parsing error.")
    logger.error.assert_called_once()


def test_uploaded_file_is_removed_after_parsing(tmp_path):
    path = write_csv(
        tmp_path / "upload.csv", [CSVExportImporter.createSampleSpoolModel()]
    )

    spools, _, logger = parse(path, delete=True)

    assert len(spools) == 1
    assert not (tmp_path / "upload.csv").exists()
    logger.info.assert_called_with("Removing uploaded csv temp-file")


def test_removing_a_vanished_upload_is_ignored(tmp_path):
    spools, errors, _ = parse(tmp_path / "gone.csv", delete=True)

    assert spools == []
    assert errors[0].startswith("CSV Parsing error.")


@pytest.mark.parametrize(
    "parser",
    [
        CSVExportImporter.DefaultCSVFormattorParser(),
        CSVExportImporter.NumberCSVFormattorParser(),
    ],
)
def test_value_formatting(parser):
    spool = SpoolModel()
    spool.noteText = "two\nlines\r"
    spool.lastUse = datetime.datetime(2024, 1, 1)

    assert parser.formatValue(spool, "noteText") == "two lines"
    assert parser.formatValue(spool, "notAField") == "-"
    assert parser.formatValue(spool, "lastUse") == "#"
    assert parser.formatValue(spool, "vendor") == "-"


def test_date_formatting():
    parser = CSVExportImporter.DateTimeCSVFormattorParser()
    spool = SpoolModel()
    spool.firstUse = datetime.datetime(2024, 1, 2, 3, 4)

    assert parser.formatValue(spool, "firstUse") == "02.01.2024 03:04"
    assert parser.formatValue(spool, "lastUse") == "-"
    assert parser.formatValue(spool, "notAField") == "-"


@pytest.mark.parametrize(
    "parser",
    [
        CSVExportImporter.DefaultCSVFormattorParser(),
        CSVExportImporter.DateTimeCSVFormattorParser(),
        CSVExportImporter.NumberCSVFormattorParser(),
    ],
)
def test_placeholder_values_are_not_assigned(parser):
    spool = SpoolModel()

    for value in ("", "-", None):
        parser.parseAndAssignFieldValue("Label", "vendor", value, spool, [], 2)

    assert spool.vendor is None
