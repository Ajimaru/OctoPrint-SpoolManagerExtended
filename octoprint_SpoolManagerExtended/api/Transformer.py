"""Convert spool models to JSON-ready dicts for the UI."""

from octoprint_SpoolManagerExtended.common import StringUtils
from octoprint_SpoolManagerExtended.common.NoteSanitizer import sanitizeNoteHtml


def calculateRemainingWeight(usedWeight, totalWeight):
    """Return total minus used weight, or None if either is missing or no number."""
    if usedWeight is None or totalWeight is None:
        return None

    if isinstance(usedWeight, (int, float)) and isinstance(totalWeight, (int, float)):
        result = totalWeight - usedWeight
        return result

    return None


def _calculateRemainingPercentage(remainingWeight, totalWeight):
    if remainingWeight is None or totalWeight is None:
        return None

    if (
        isinstance(remainingWeight, (int, float))
        and isinstance(totalWeight, (int, float))
        and (totalWeight > 0)
    ):
        result = remainingWeight / (totalWeight / 100.0)
        return result

    return None


def _calculateUsedPercentage(usedWeight, totalWeight):
    if usedWeight is None or totalWeight is None:
        return None

    if (
        isinstance(usedWeight, (int, float))
        and isinstance(totalWeight, (int, float))
        and (totalWeight > 0)
    ):
        result = usedWeight / (totalWeight / 100.0)
        return result

    return None


def transformSpoolModelToDict(spoolModel):
    """Return a spool model as JSON-ready dict with formatted dates and weights."""
    spoolAsDict = spoolModel.__data__

    # Date time needs to be converted
    spoolAsDict["firstUse"] = StringUtils.formatDateTime(spoolModel.firstUse)
    spoolAsDict["lastUse"] = StringUtils.formatDateTime(spoolModel.lastUse)
    spoolAsDict["purchasedOn"] = StringUtils.formatDateTime(spoolModel.purchasedOn)

    # Rendered as HTML in the browser; notes stored before cleaning existed are cleaned
    # here.
    spoolAsDict["noteHtml"] = sanitizeNoteHtml(spoolModel.noteHtml)

    spoolAsDict["created"] = StringUtils.formatDateTime(spoolModel.created)
    spoolAsDict["updated"] = StringUtils.formatDateTime(spoolModel.updated)

    totalWeight = spoolModel.totalWeight
    usedWeight = spoolModel.usedWeight
    remainingWeight = calculateRemainingWeight(usedWeight, totalWeight)
    remainingPercentage = _calculateUsedPercentage(remainingWeight, totalWeight)
    usedPercentage = _calculateUsedPercentage(usedWeight, totalWeight)

    spoolAsDict["remainingWeight"] = StringUtils.formatFloat(remainingWeight)
    spoolAsDict["remainingPercentage"] = StringUtils.formatFloat(remainingPercentage)
    spoolAsDict["usedPercentage"] = StringUtils.formatFloat(usedPercentage)

    # Decimal and date time needs to be converted. ATTENTION original fields will be
    # modified
    spoolAsDict["totalWeight"] = StringUtils.formatFloat(spoolModel.totalWeight)
    spoolAsDict["spoolWeight"] = StringUtils.formatFloat(spoolModel.spoolWeight)
    spoolAsDict["usedWeight"] = StringUtils.formatFloat(spoolModel.usedWeight)

    usedLength = spoolModel.usedLength
    totalLength = spoolModel.totalLength
    remainingLength = calculateRemainingWeight(usedLength, totalLength)
    remainingLengthPercentage = _calculateUsedPercentage(remainingLength, totalLength)
    usedLengthPercentage = _calculateUsedPercentage(usedLength, totalLength)

    spoolAsDict["remainingLength"] = StringUtils.formatInt(remainingLength)
    spoolAsDict["remainingLengthPercentage"] = StringUtils.formatInt(
        remainingLengthPercentage
    )
    spoolAsDict["usedLengthPercentage"] = StringUtils.formatInt(usedLengthPercentage)

    # spoolAsDict["temperature"] = StringUtils.formatSave("{:.02f}",
    # spoolAsDict["temperature"], "") spoolAsDict["weight"] =
    # StringUtils.formatSave("{:.02f}", spoolAsDict["weight"], "")
    # spoolAsDict["remainingWeight"] = StringUtils.formatSave("{:.02f}",
    # spoolAsDict["remainingWeight"], "") spoolAsDict["usedLength"] =
    # StringUtils.formatSave("{:.02f}", spoolAsDict["usedLength"], "")
    # spoolAsDict["usedLength"] = StringUtils.formatSave("{:.02f}",
    # spoolAsDict["usedLength"], "")

    return spoolAsDict


def transformAllSpoolModelsToDict(allSpoolModels):
    """Return a list of spool models as JSON-ready dicts."""
    result = []
    if allSpoolModels is not None:
        for job in allSpoolModels:
            spoolAsDict = transformSpoolModelToDict(job)
            result.append(spoolAsDict)
    return result
