"""CSV export of spools and the import that reads it back, including its error reports."""

import csv
import datetime
import json
import math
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


FIELDS = [column.fieldName for column in CSVExportImporter.ALL_COLUMNS.values()]


def values_of(spool):
    return {field: getattr(spool, field) for field in FIELDS}


def test_the_example_fills_every_column(tmp_path):
    header, row = csv.reader(
        "".join(
            CSVExportImporter.transform2CSV([CSVExportImporter.createSampleSpoolModel()])
        ).splitlines()
    )

    cells = dict(zip(header, row, strict=True))
    empty = [label for label, value in cells.items() if value in ("", "-", "#")]
    assert empty == []
    assert header == [column["label"] for column in CSVExportImporter.columnList()]


def test_the_example_reads_back_with_the_same_values(tmp_path):
    sample = CSVExportImporter.createSampleSpoolModel()

    (spool,), errors, _ = parse(write_csv(tmp_path / "spools.csv", [sample]))

    assert errors == []
    assert values_of(spool) == values_of(sample)


def test_a_spool_without_a_name_can_be_read_back(tmp_path):
    spools = [SpoolModel(displayName="", vendor="Acme"), SpoolModel(displayName=None)]

    read, errors, _ = parse(write_csv(tmp_path / "spools.csv", spools))

    assert errors == []
    assert [(spool.displayName, spool.vendor) for spool in read] == [
        (None, "Acme"),
        (None, None),
    ]


def test_the_example_is_a_plausible_spool():
    sample = CSVExportImporter.createSampleSpoolModel()

    assert sample.material == "PETG"
    assert 220 <= sample.minTemperature <= sample.temperature <= sample.maxTemperature
    assert 60 <= sample.minBedTemperature <= sample.bedTemperature
    assert sample.bedTemperature <= sample.maxBedTemperature
    assert sample.usedWeight < sample.totalWeight
    # weight and length of a 1.75 mm filament belong together
    gramsPerMeter = math.pi * (sample.diameter / 2) ** 2 * sample.density
    assert sample.totalLength / 1000 * gramsPerMeter == pytest.approx(
        sample.totalWeight, rel=0.01
    )
    assert sample.usedLength / 1000 * gramsPerMeter == pytest.approx(
        sample.usedWeight, rel=0.01
    )


@pytest.mark.parametrize(
    "text",
    [
        'say "hi", ok',
        '"',
        "a,b;c",
        "Grün äöüß € 日本",
        "first line\nsecond line",
        "it's `quoted`",
    ],
)
def test_text_survives_export_and_import(tmp_path, text):
    spool = SpoolModel(displayName=text, vendor="Acme", noteText=text)

    (back,), errors, _ = parse(write_csv(tmp_path / "spools.csv", [spool]))

    assert errors == []
    assert (back.displayName, back.vendor, back.noteText) == (text, "Acme", text)


@pytest.mark.parametrize(
    "labels", [[], ["silk"], ["silk", "new, sealed"], ["a;b", "c"], ['"x"']]
)
def test_labels_survive_export_and_import(tmp_path, labels):
    spool = SpoolModel(displayName="PLA", labels=json.dumps(labels))

    (back,), errors, _ = parse(write_csv(tmp_path / "spools.csv", [spool]))

    assert errors == []
    assert json.loads(back.labels or "[]") == labels


def test_labels_are_typed_with_semicolons(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Labels"\n"PLA","silk; new ;"\n')

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert json.loads(spool.labels) == ["silk", "new"]


@pytest.mark.parametrize(
    "isActive, isTemplate", [(True, None), (False, None), (True, True), (False, True)]
)
def test_status_survives_export_and_import(tmp_path, isActive, isTemplate):
    spool = SpoolModel(displayName="PLA", isActive=isActive, isTemplate=isTemplate)

    (back,), errors, _ = parse(write_csv(tmp_path / "spools.csv", [spool]))

    assert errors == []
    assert back.isActive is isActive
    assert bool(back.isTemplate) is bool(isTemplate)


@pytest.mark.parametrize(
    "text, expected",
    [("yes", True), ("No", False), ("TRUE", True), ("false", False), ("1", True)],
)
def test_ways_to_write_yes_and_no(tmp_path, text, expected):
    path = tmp_path / "spools.csv"
    path.write_text(f'"Spool Name","Active"\n"PLA","{text}"\n')

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert spool.isActive is expected


def test_a_file_saved_by_excel_is_read(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text(
        "Spool Name,Vendor\r\nGrün,Acme\r\n", encoding="utf-8-sig", newline=""
    )

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert (spool.displayName, spool.vendor) == ("Grün", "Acme")


def test_a_file_with_another_encoding_is_refused(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_bytes("Spool Name\nGrün\n".encode("latin-1"))

    spools, errors, _ = parse(path)

    assert spools == []
    assert errors == [
        "The file is not UTF-8 encoded. Save it as CSV UTF-8 and try again."
    ]


def test_empty_lines_are_no_spools(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Vendor"\n\n"PLA","Acme"\n,\n"",""\n\n')

    spools, errors, _ = parse(path)

    assert errors == []
    assert [spool.displayName for spool in spools] == ["PLA"]


def test_files_of_older_versions_are_read(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text(
        '"Spool Name","First use [dd.mm.yyyy hh:mm]","Last use [dd.mm.yyyy hh:mm]",'
        '"Purchased on [dd.mm.yyyy]"\n'
        '"PLA","02.03.2020 10:33","-","01.02.2020 00:00"\n'
    )

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert spool.firstUse == datetime.datetime(2020, 3, 2, 10, 33)
    assert spool.lastUse is None
    assert spool.purchasedOn == datetime.date(2020, 2, 1)
    assert spool.isActive is None


@pytest.mark.parametrize(
    "text", ["2020-03-02", "2020-03-02 10:33", "2020-03-02T10:33:00", "02.03.2020"]
)
def test_dates_are_read_in_the_usual_ways(tmp_path, text):
    path = tmp_path / "spools.csv"
    path.write_text(f'"Spool Name","First use [yyyy-mm-dd hh:mm:ss]"\n"PLA","{text}"\n')

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert spool.firstUse.date() == datetime.date(2020, 3, 2)


def test_length_may_have_decimals_but_a_temperature_not(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text(
        '"Spool Name","Total length [mm]","Temperature [C]"\n'
        '"A","1000.5","210.0"\n"B","1000","210.5"\n'
    )

    spools, errors, _ = parse(path)

    assert spools == []
    assert errors == ["[3] Temperature [C]: '210.5' is not a whole number"]


@pytest.mark.parametrize(
    "value, reason",
    [
        ("12,5", "use a point as decimal separator"),
        ("nan", "is not a number"),
        ("inf", "is not a number"),
        ("12 g", "is not a number"),
    ],
)
def test_wrong_numbers_are_row_errors(tmp_path, value, reason):
    path = tmp_path / "spools.csv"
    path.write_text(f'"Spool Name","Cost"\n"A","{value}"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert len(errors) == 1
    assert errors[0].startswith("[2] Cost: ")
    assert reason in errors[0]


def test_every_wrong_row_is_reported_with_its_line(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text(
        '"Spool Name","Note","Cost"\n'
        '"A","two\nlines","x"\n'
        '"B","","1"\n'
        '"","","2"\n'
        '"C","","3","more"\n'
    )

    spools, errors, _ = parse(path)

    assert spools == []
    assert [error.split(" ")[0] for error in errors] == ["[2]", "[5]", "[6]"]
    assert "more cells than the header" in errors[2]


def test_many_wrong_rows_are_cut_off(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Cost"\n' + '"A","x"\n' * 70)

    _, errors, _ = parse(path)

    assert len(errors) == 51
    assert errors[-1] == "... and 20 more"


def test_a_name_that_does_not_fit_the_database_is_a_row_error(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name"\n"' + "x" * 256 + '"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert errors == ["[2] Spool Name: longer than 255 characters"]


def test_a_column_twice_is_refused(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Vendor","Vendor"\n"A","B","C"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert errors == ["The column 'Vendor' appears more than once."]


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
    assert spool.purchasedOn == datetime.date(2020, 2, 1)
    assert (spool.dryingTemperature, spool.dryingTime, spool.td) == (55, 8, 1.5)
    assert (
        spool.offsetTemperature,
        spool.offsetBedTemperature,
        spool.offsetEnclosureTemperature,
    ) == (5, -5, 2)
    assert (spool.bedTemperature, spool.enclosureTemperature) == (60, 30)
    assert spool.color == "#abcdef"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("#ABCDEF", "#abcdef"),
        ("#FFF", "#ffffff"),
        ("#fff;#00F", "#ffffff;#0000ff"),
        ("transparent:#ABC", "transparent:#aabbcc"),
        ("Transparent", "transparent"),
        ("Rainbow", "rainbow"),
        # neither the short nor the long form: left alone
        ("#ffff", "#ffff"),
        ("#abcde", "#abcde"),
    ],
)
def test_color_codes_are_stored_in_one_form(tmp_path, text, expected):
    path = tmp_path / "colors.csv"
    path.write_text(f"Spool Name,Color Code [hex]\nPLA,{text}\n", encoding="utf-8")

    (spool,), errors, _ = parse(path)

    assert errors == []
    assert spool.color == expected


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
    assert errors == ["The mandatory column 'Spool Name' is missing."]


def test_missing_mandatory_value(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Vendor"\n"","Acme"\n')

    spools, errors, logger = parse(path)

    assert spools == []
    assert errors == ["[2] Spool Name: a value is needed"]
    logger.error.assert_called_once()


def test_bad_numbers_are_reported_as_written(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Density [g/cm3]"\n"Broken","<b>heavy</b>"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert errors == ["[2] Density [g/cm3]: '<b>heavy</b>' is not a number"]


def test_unreadable_file_is_reported(tmp_path):
    spools, errors, logger = parse(tmp_path)

    assert spools == []
    assert errors == ["The CSV file could not be read. See the server log for details."]
    logger.exception.assert_called_once()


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
    assert errors[0].startswith("The CSV file could not be read.")


def test_quotes_an_older_version_did_not_escape_are_no_silent_mix_up(tmp_path):
    path = tmp_path / "spools.csv"
    path.write_text('"Spool Name","Vendor"\n"PLA "matt", new","Acme"\n')

    spools, errors, _ = parse(path)

    assert spools == []
    assert len(errors) == 1
    assert errors[0].startswith("[2] no valid CSV")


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

    assert parser.formatValue(spool, "noteText") == "two\nlines"
    assert parser.formatValue(spool, "notAField") == "-"
    assert parser.formatValue(spool, "lastUse") == "#"
    assert parser.formatValue(spool, "vendor") == "-"


def test_date_formatting():
    parser = CSVExportImporter.DateTimeCSVFormattorParser()
    spool = SpoolModel()
    spool.firstUse = datetime.datetime(2024, 1, 2, 3, 4)

    assert parser.formatValue(spool, "firstUse") == "2024-01-02 03:04:00"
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
