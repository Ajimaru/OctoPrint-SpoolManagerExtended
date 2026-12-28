"""Export spools to CSV and import them back."""

import csv
import datetime
import io
import json
import math
import os
import re

from octoprint_SpoolManagerExtended.common.StringUtils import N_
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

FORMAT_DATETIME = "%Y-%m-%d %H:%M:%S"
FORMAT_DATE = "%Y-%m-%d"
# Also read: shorter ISO forms, and what this plugin wrote before 2.0.
READABLE_DATE_FORMATS = (
    FORMAT_DATETIME,
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    FORMAT_DATE,
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y",
)

COLUMN_DISPLAY_NAME = "Spool Name"
COLUMN_COLOR_NAME = "Color Name"
COLUMN_COLOR_CODE = "Color Code [hex]"
COLUMN_FINISH = "Finish"
COLUMN_VENDOR = "Vendor"
COLUMN_MATERIAL = "Material"
COLUMN_MATERIAL_CHARACTERISTIC = "Material Characteristic"
COLUMN_LABELS = "Labels"
COLUMN_SERIALNUMBER = "Serialnumber"
COLUMN_BATCHNUMBER = "Batchnumber"
COLUMN_DENSITY = "Density [g/cm3]"
COLUMN_DIAMETER = "Diameter [mm]"
COLUMN_DIAMETER_TOLERANCE = "Diameter Tolerance[mm]"
COLUMN_FLOWRATECOMPENSATION = "Flow rate compensation [%]"
COLUMN_TEMPERATURE = "Temperature [C]"
COLUMN_TEMPERATURE_MIN = "Min Temperature [C]"
COLUMN_TEMPERATURE_MAX = "Max Temperature [C]"
COLUMN_TEMPERATURE_BED = "Bed Temperature [C]"
COLUMN_TEMPERATURE_BED_MIN = "Min Bed Temperature [C]"
COLUMN_TEMPERATURE_BED_MAX = "Max Bed Temperature [C]"
COLUMN_TEMPERATURE_ENCLOSURE = "Enclosure Temperature [C]"
COLUMN_TEMPERATURE_DRYING = "Drying Temperature [C]"
COLUMN_TIME_DRYING = "Drying Time [h]"
COLUMN_TD = "TD [mm]"
COLUMN_OFFSET_TEMPERATURE = "Offset Temperature [C]"
COLUMN_OFFSET_TEMPERATURE_BED = "Offset Bed Temperature [C]"
COLUMN_OFFSET_TEMPERATURE_ENCLOSURE = "Offset Enclosure Temperature [C]"
COLUMN_TOTAL_WEIGHT = "Total weight [g]"
COLUMN_SPOOL_WEIGHT = "Spool weight [g]"
COLUMN_USED_WEIGHT = "Used weight [g]"
COLUMN_TOTAL_LENGTH = "Total length [mm]"
COLUMN_USED_LENGTH = "Used length [mm]"
COLUMN_FIST_USE_DATETIME = "First use [yyyy-mm-dd hh:mm:ss]"
COLUMN_LAST_USE_DATETIME = "Last use [yyyy-mm-dd hh:mm:ss]"
COLUMN_PURCHASED_FROM = "Purchased from"
COLUMN_PURCHASED_DATE = "Purchased on [yyyy-mm-dd]"
COLUMN_COST = "Cost"
COLUMN_COST_UNIT = "Cost unit"
COLUMN_ACTIVE = "Active"
COLUMN_TEMPLATE = "Template"
COLUMN_NOTE = "Note"

# Headers older versions wrote -> the column they belong to now
LEGACY_COLUMN_NAMES = {
    "First use [dd.mm.yyyy hh:mm]": COLUMN_FIST_USE_DATETIME,
    "Last use [dd.mm.yyyy hh:mm]": COLUMN_LAST_USE_DATETIME,
    "Purchased on [dd.mm.yyyy]": COLUMN_PURCHASED_DATE,
}

MAX_REPORTED_ERRORS = 50
MAX_TEXT_LENGTH = 65535


##########################################################################################
class CSVColumn:
    """A CSV column: model field, label, description and its formatter/parser."""

    fieldName = ""
    columnLabel = ""
    description = ""
    formattorParser = None

    def __init__(self, fieldName, columnLabel, description, formattorParser):
        self.fieldName = fieldName
        self.columnLabel = columnLabel
        self.description = description
        self.formattorParser = formattorParser

    def getCSV(self, spoolModel):
        """Return the column value of a spool as CSV text."""
        return str(self.formattorParser.formatValue(spoolModel, self.fieldName))

    def parseAndAssignFieldValue(
        self, fieldValue, printJobModel, errorCollection, lineNumber
    ):
        """Parse a CSV value and assign it to the spool; errors go to the collection."""
        try:
            self.formattorParser.parseAndAssignFieldValue(
                self.columnLabel,
                self.fieldName,
                fieldValue,
                printJobModel,
                errorCollection,
                lineNumber,
            )
        except ValueError as e:
            _addRowError(errorCollection, lineNumber, self.columnLabel + ": " + str(e))


def _addRowError(errorCollection, lineNumber, message):
    errorCollection.append("[{}] {}".format(lineNumber, message))


################################################################ ALL FORMATTOR AND PARSERS


def _isPlaceholder(fieldValue):
    return fieldValue is None or fieldValue in ("", "-")


def _normalizeColorCode(colorCode):
    # The dialogs write "#rrggbb" in lower case. A color code can hold several of them, as
    # in "#ff0000;#0000ff" or "transparent:#ff0000".
    return re.sub(
        "#([0-9a-f]{3})(?![0-9a-f])",
        lambda match: "#" + "".join(digit * 2 for digit in match.group(1)),
        colorCode.lower(),
    )


class DefaultCSVFormattorParser:
    """Formatter/parser for plain text fields."""

    def formatValue(self, printJob, fieldName):
        """Return the field of a spool as CSV text, or "-" if it is missing."""
        value = getattr(printJob, fieldName, None)
        if value is None:
            return "-"
        if not isinstance(value, (int, float, str)):
            return "#"  # workaround to identify not correct mapped values
        # The note editor ends every text with a line break.
        return str(value).replace("\r", "").rstrip("\n") or "-"

    def parseAndAssignFieldValue(
        self,
        fieldLabel,
        fieldName,
        fieldValue,
        printJobModel,
        errorCollection,
        lineNumber,
    ):
        """Parse a CSV value and set the field of the spool.

        Raises:
            ValueError: The value does not fit the field.
        """
        if _isPlaceholder(fieldValue):
            return

        if "color" == fieldName:
            fieldValue = _normalizeColorCode(fieldValue)

        field = SpoolModel._meta.fields.get(fieldName)
        maxLength = getattr(field, "max_length", None) or MAX_TEXT_LENGTH
        if len(fieldValue) > maxLength:
            raise ValueError("longer than {} characters".format(maxLength))

        setattr(printJobModel, fieldName, fieldValue)


class LabelsCSVFormattorParser:
    """Formatter/parser for the labels, which are stored as a JSON list."""

    def formatValue(self, printJob, fieldName):
        """Return the labels separated by "; ", as JSON if a label holds a semicolon."""
        try:
            labels = json.loads(getattr(printJob, fieldName, None) or "[]")
        except ValueError:
            labels = []
        if not isinstance(labels, list) or not labels:
            return "-"
        labels = [str(label) for label in labels]
        text = "; ".join(labels)
        return text if self._split(text) == labels else json.dumps(labels)

    @staticmethod
    def _split(text):
        if text.startswith("["):
            try:
                labels = json.loads(text)
            except ValueError:
                labels = None
            if isinstance(labels, list):
                return [str(label) for label in labels]
        return [label.strip() for label in text.split(";") if label.strip()]

    def parseAndAssignFieldValue(
        self,
        fieldLabel,
        fieldName,
        fieldValue,
        printJobModel,
        errorCollection,
        lineNumber,
    ):
        """Parse the labels of a CSV cell and set the field of the spool."""
        if _isPlaceholder(fieldValue):
            return
        labels = json.dumps(self._split(fieldValue))
        if len(labels) > MAX_TEXT_LENGTH:
            raise ValueError("longer than {} characters".format(MAX_TEXT_LENGTH))
        setattr(printJobModel, fieldName, labels)


class YesNoCSVFormattorParser:
    """Formatter/parser for yes/no fields."""

    def formatValue(self, printJob, fieldName):
        """Return "yes" or "no"; a missing value is a no."""
        return "yes" if getattr(printJob, fieldName, None) else "no"

    def parseAndAssignFieldValue(
        self,
        fieldLabel,
        fieldName,
        fieldValue,
        printJobModel,
        errorCollection,
        lineNumber,
    ):
        """Parse yes/no, true/false or 1/0 and set the field of the spool.

        Raises:
            ValueError: It is something else.
        """
        if _isPlaceholder(fieldValue):
            return
        text = fieldValue.lower()
        if text in ("yes", "true", "1"):
            setattr(printJobModel, fieldName, True)
        elif text in ("no", "false", "0"):
            setattr(printJobModel, fieldName, False)
        else:
            raise ValueError("'{}' is neither yes nor no".format(fieldValue))


class DateTimeCSVFormattorParser:
    """Formatter/parser for date and time fields."""

    def __init__(self, dateOnly=False):
        self.dateOnly = dateOnly

    def formatValue(self, printJob, fieldName):
        """Return the field of a spool as CSV text, or "-" if it is missing."""
        value = getattr(printJob, fieldName, None)
        if value is None or "" == value:
            return "-"
        return value.strftime(FORMAT_DATE if self.dateOnly else FORMAT_DATETIME)

    def parseAndAssignFieldValue(
        self,
        fieldLabel,
        fieldName,
        fieldValue,
        printJobModel,
        errorCollection,
        lineNumber,
    ):
        """Parse a CSV value and set the field of the spool.

        Raises:
            ValueError: It is no date in a known format.
        """
        if _isPlaceholder(fieldValue):
            return
        for dateFormat in READABLE_DATE_FORMATS:
            try:
                value = datetime.datetime.strptime(fieldValue, dateFormat)
            except ValueError:
                continue
            setattr(printJobModel, fieldName, value.date() if self.dateOnly else value)
            return
        raise ValueError(
            "'{}' is not a date like {}".format(
                fieldValue, "2026-01-31" if self.dateOnly else "2026-01-31 14:30:00"
            )
        )


class NumberCSVFormattorParser:
    """Formatter/parser for number fields."""

    def __init__(self, wholeNumber=False):
        self.wholeNumber = wholeNumber

    def formatValue(self, printJob, fieldName):
        """Return the field of a spool as CSV text, or "-" if it is missing."""
        return DefaultCSVFormattorParser().formatValue(printJob, fieldName)

    def parseAndAssignFieldValue(
        self, fieldLabel, fieldName, fieldValue, spoolModel, errorCollection, lineNumber
    ):
        """Parse a CSV value and set the field of the spool.

        Raises:
            ValueError: It is no number, or not a whole one where that is needed.
        """
        if _isPlaceholder(fieldValue):
            return
        try:
            number = float(fieldValue)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            message = "'{}' is not a number".format(fieldValue)
            if "," in fieldValue:
                message += " (use a point as decimal separator)"
            raise ValueError(message)
        if self.wholeNumber:
            if number != int(number):
                raise ValueError("'{}' is not a whole number".format(fieldValue))
            number = int(number)
        setattr(spoolModel, fieldName, number)


class LengthCSVFormattorParser(NumberCSVFormattorParser):
    """Formatter/parser for lengths: whole millimeters, a fraction is rounded."""

    def parseAndAssignFieldValue(
        self, fieldLabel, fieldName, fieldValue, spoolModel, errorCollection, lineNumber
    ):
        """Parse a CSV value and set the field of the spool, rounded."""
        super().parseAndAssignFieldValue(
            fieldLabel, fieldName, fieldValue, spoolModel, errorCollection, lineNumber
        )
        value = getattr(spoolModel, fieldName)
        if value is not None:
            setattr(spoolModel, fieldName, round(value))


##########################################################################################
_TEXT = DefaultCSVFormattorParser()
_NUMBER = NumberCSVFormattorParser()
_WHOLE_NUMBER = NumberCSVFormattorParser(wholeNumber=True)
_LENGTH = LengthCSVFormattorParser()
_DATE_TIME = DateTimeCSVFormattorParser()
_YES_NO = YesNoCSVFormattorParser()

## ALL COLUMNS WITH THEIR PARSER/EXPORTER, in the order of the file
ALL_COLUMNS = {
    label: CSVColumn(fieldName, label, description, formattorParser)
    for label, fieldName, formattorParser, description in (
        (COLUMN_DISPLAY_NAME, "displayName", _TEXT, ""),
        (COLUMN_COLOR_NAME, "colorName", _TEXT, ""),
        (COLUMN_COLOR_CODE, "color", _TEXT, N_("like #ff0000")),
        (COLUMN_FINISH, "finish", _TEXT, N_("silk, matt, marble, metal, glow or text")),
        (COLUMN_VENDOR, "vendor", _TEXT, ""),
        (COLUMN_MATERIAL, "material", _TEXT, ""),
        (COLUMN_MATERIAL_CHARACTERISTIC, "materialCharacteristic", _TEXT, ""),
        (
            COLUMN_LABELS,
            "labels",
            LabelsCSVFormattorParser(),
            N_("separated by semicolons"),
        ),
        (COLUMN_SERIALNUMBER, "code", _TEXT, ""),
        (COLUMN_BATCHNUMBER, "batchNumber", _TEXT, ""),
        (COLUMN_DENSITY, "density", _NUMBER, ""),
        (COLUMN_DIAMETER, "diameter", _NUMBER, ""),
        (COLUMN_DIAMETER_TOLERANCE, "diameterTolerance", _NUMBER, ""),
        (
            COLUMN_FLOWRATECOMPENSATION,
            "flowRateCompensation",
            _WHOLE_NUMBER,
            N_("whole number"),
        ),
        (COLUMN_TEMPERATURE, "temperature", _WHOLE_NUMBER, N_("whole number")),
        (COLUMN_TEMPERATURE_MIN, "minTemperature", _WHOLE_NUMBER, N_("whole number")),
        (COLUMN_TEMPERATURE_MAX, "maxTemperature", _WHOLE_NUMBER, N_("whole number")),
        (COLUMN_TEMPERATURE_BED, "bedTemperature", _WHOLE_NUMBER, N_("whole number")),
        (
            COLUMN_TEMPERATURE_BED_MIN,
            "minBedTemperature",
            _WHOLE_NUMBER,
            N_("whole number"),
        ),
        (
            COLUMN_TEMPERATURE_BED_MAX,
            "maxBedTemperature",
            _WHOLE_NUMBER,
            N_("whole number"),
        ),
        (
            COLUMN_TEMPERATURE_ENCLOSURE,
            "enclosureTemperature",
            _WHOLE_NUMBER,
            N_("whole number"),
        ),
        (
            COLUMN_TEMPERATURE_DRYING,
            "dryingTemperature",
            _WHOLE_NUMBER,
            N_("whole number"),
        ),
        (COLUMN_TIME_DRYING, "dryingTime", _WHOLE_NUMBER, N_("whole number")),
        (COLUMN_TD, "td", _NUMBER, N_("transmission distance, 0.1 to 100")),
        (
            COLUMN_OFFSET_TEMPERATURE,
            "offsetTemperature",
            _WHOLE_NUMBER,
            N_("whole number, may be negative"),
        ),
        (
            COLUMN_OFFSET_TEMPERATURE_BED,
            "offsetBedTemperature",
            _WHOLE_NUMBER,
            N_("whole number, may be negative"),
        ),
        (
            COLUMN_OFFSET_TEMPERATURE_ENCLOSURE,
            "offsetEnclosureTemperature",
            _WHOLE_NUMBER,
            N_("whole number, may be negative"),
        ),
        (COLUMN_TOTAL_WEIGHT, "totalWeight", _NUMBER, N_("filament of the full spool")),
        (COLUMN_SPOOL_WEIGHT, "spoolWeight", _NUMBER, N_("empty spool")),
        (COLUMN_USED_WEIGHT, "usedWeight", _NUMBER, ""),
        (COLUMN_TOTAL_LENGTH, "totalLength", _LENGTH, N_("filament of the full spool")),
        (COLUMN_USED_LENGTH, "usedLength", _LENGTH, ""),
        (COLUMN_FIST_USE_DATETIME, "firstUse", _DATE_TIME, ""),
        (COLUMN_LAST_USE_DATETIME, "lastUse", _DATE_TIME, ""),
        (COLUMN_PURCHASED_FROM, "purchasedFrom", _TEXT, ""),
        (
            COLUMN_PURCHASED_DATE,
            "purchasedOn",
            DateTimeCSVFormattorParser(dateOnly=True),
            "",
        ),
        (COLUMN_COST, "cost", _NUMBER, ""),
        (COLUMN_COST_UNIT, "costUnit", _TEXT, ""),
        (COLUMN_ACTIVE, "isActive", _YES_NO, N_("yes or no, yes if left out")),
        (COLUMN_TEMPLATE, "isTemplate", _YES_NO, N_("yes or no, no if left out")),
        (COLUMN_NOTE, "noteText", _TEXT, N_("plain text")),
    )
}

mandatoryFieldNames = [COLUMN_DISPLAY_NAME]


def columnList():
    """Return the columns for the settings: label, mandatory, description."""
    return [
        {
            "label": label,
            "mandatory": label in mandatoryFieldNames,
            "description": column.description,
        }
        for label, column in ALL_COLUMNS.items()
    ]


######################################################################### -> EXPORT TO CSV


def _toCSVLine(values):
    line = io.StringIO()
    csv.writer(line, quoting=csv.QUOTE_ALL, lineterminator="\n").writerow(values)
    return line.getvalue()


def transform2CSV(allJobs):
    """Return the given spools as CSV text, header line first."""
    yield _toCSVLine(ALL_COLUMNS)

    for job in allJobs or []:
        yield _toCSVLine([column.getCSV(job) for column in ALL_COLUMNS.values()])


############################################################################ -> IMPORT CSV


def _readHeader(row, errorCollection):
    # The columns by their position in the file. Unknown ones are left out.
    columnOrderInFile = {}
    for columnIndex, label in enumerate(row):
        label = label.strip()
        column = ALL_COLUMNS.get(LEGACY_COLUMN_NAMES.get(label, label))
        if column is None:
            continue
        if column in columnOrderInFile.values():
            errorCollection.append(
                "The column '{}' appears more than once.".format(column.columnLabel)
            )
        columnOrderInFile[columnIndex] = column

    # e.g. the inventory report: without this check, an almost empty column mapping would
    # import near-empty spools
    if not columnOrderInFile:
        errorCollection.append(
            "This CSV does not look like a SpoolManager export - no known columns found. "
            "Please use a file exported via SpoolManager (Settings -> Export / Import)."
        )
        return columnOrderInFile

    foundLabels = [column.columnLabel for column in columnOrderInFile.values()]
    for label in mandatoryFieldNames:
        if label not in foundLabels:
            errorCollection.append(
                "The mandatory column '{}' is missing.".format(label),
            )
    return columnOrderInFile


def _readSpool(row, headerLength, columnOrderInFile, errorCollection, lineNumber):
    if any(cell.strip() for cell in row[headerLength:]):
        _addRowError(
            errorCollection, lineNumber, "more cells than the header has columns"
        )
        return None
    spoolModel = SpoolModel()
    for columnIndex, column in columnOrderInFile.items():
        value = row[columnIndex].strip() if columnIndex < len(row) else ""
        if value == "":
            if column.columnLabel in mandatoryFieldNames:
                _addRowError(
                    errorCollection,
                    lineNumber,
                    column.columnLabel + ": a value is needed",
                )
            continue
        column.parseAndAssignFieldValue(value, spoolModel, errorCollection, lineNumber)
    return spoolModel


def parseCSV(
    csvFile4Import,
    updateParsingStatus,
    errorCollection,
    logger,
    deleteAfterParsing=True,
):
    """Parse a CSV file into spool models.

    Args:
        csvFile4Import: Path of the CSV file.
        updateParsingStatus: Callback that reports the progress.
        errorCollection: List that collects parse errors.
    """

    result = list()  # List with printJobModels
    lineNumber = 0
    try:
        with open(csvFile4Import, encoding="utf-8-sig", newline="") as csv_file:
            csv_reader = csv.reader(csv_file, delimiter=",", strict=True)
            header = None
            columnOrderInFile = {}
            nextLineNumber = 1
            for row in csv_reader:
                # A cell may span several lines: name the one the row starts on.
                lineNumber = nextLineNumber
                nextLineNumber = csv_reader.line_num + 1
                if not any(cell.strip() for cell in row):
                    continue
                updateParsingStatus(str(lineNumber))

                if header is None:
                    header = row
                    columnOrderInFile = _readHeader(row, errorCollection)
                    if errorCollection:
                        break
                else:
                    spoolModel = _readSpool(
                        row, len(header), columnOrderInFile, errorCollection, lineNumber
                    )
                    if spoolModel is not None:
                        result.append(spoolModel)
    except UnicodeDecodeError:
        errorCollection.append(
            "The file is not UTF-8 encoded. Save it as CSV UTF-8 and try again."
        )
    except csv.Error as e:
        _addRowError(errorCollection, lineNumber + 1, "no valid CSV (" + str(e) + ")")
    except Exception:
        # the exception names the path of the uploaded temp file
        logger.exception("CSV parsing error in line " + str(lineNumber))
        errorCollection.append(
            "The CSV file could not be read. See the server log for details."
        )
    finally:
        if deleteAfterParsing:
            logger.info("Removing uploaded csv temp-file")
            try:
                os.remove(csvFile4Import)
            except Exception:
                pass

    if errorCollection:
        logger.error("CSV file not imported, %s error(s) found", len(errorCollection))
        surplus = len(errorCollection) - MAX_REPORTED_ERRORS
        if surplus > 0:
            errorCollection[MAX_REPORTED_ERRORS:] = ["... and {} more".format(surplus)]
        return []
    return result


########################################################################## -> SAMPLE SPOOL
def createSampleSpoolModel():
    """Return a sample spool for the example CSV file, with a value in every column."""
    s1 = SpoolModel()
    s1.displayName = "Example Spool #1"
    s1.colorName = "signal red"
    s1.color = "#ff0000"
    s1.finish = "silk"
    s1.vendor = "The Spool Company"
    s1.material = "PETG"
    s1.materialCharacteristic = "High Speed"
    s1.labels = json.dumps(["outdoor", "opened"])
    s1.code = "X000SKGR05"
    s1.batchNumber = "2025-11-A7"
    s1.density = 1.27
    s1.diameter = 1.75
    s1.diameterTolerance = 0.02
    s1.flowRateCompensation = 98
    s1.temperature = 240
    s1.minTemperature = 230
    s1.maxTemperature = 250
    s1.bedTemperature = 80
    s1.minBedTemperature = 70
    s1.maxBedTemperature = 90
    s1.enclosureTemperature = 35
    s1.dryingTemperature = 65
    s1.dryingTime = 8
    s1.td = 4.2
    s1.offsetTemperature = 5
    s1.offsetBedTemperature = -5
    s1.offsetEnclosureTemperature = 2
    s1.totalWeight = 1000.0
    s1.spoolWeight = 212.5
    s1.usedWeight = 123.4
    s1.totalLength = 327364
    s1.usedLength = 40397
    s1.firstUse = datetime.datetime(2026, 1, 15, 10, 33)
    s1.lastUse = datetime.datetime(2026, 2, 3, 18, 5, 27)
    s1.purchasedFrom = "Filament Shop"
    s1.purchasedOn = datetime.date(2026, 1, 10)
    s1.cost = 24.9
    s1.costUnit = "€"
    s1.isActive = True
    s1.isTemplate = False
    s1.noteText = 'Dry before printing, sticks well to the "textured" plate.'
    return s1
