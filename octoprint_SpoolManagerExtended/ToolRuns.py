"""Read from a G-code file which tool extrudes when, to split a count of the whole job."""

import re

_EXTRUSION = re.compile(rb"E([-+]?(?:\d+\.?\d*|\.\d+))")
_TOOL_CHANGE = re.compile(rb"T(\d+)(?=\s|;|$)")
_MOVES = (b"G0", b"G1", b"G2", b"G3")


class ToolRuns:
    """
    The runs of a G-code file: what is extruded between two tool changes, in the order of
    the file. Within a run a single tool extrudes, so a count of the whole job tells how
    far each tool got, wherever the job ended.

    Counted as Klipper does (print_stats.filament_used): retractions are taken off, the
    extruder is relative after M83 as well as after G91, and a tool starts at zero.
    """

    def __init__(self, runs):
        self._runs = runs

    @classmethod
    def read(cls, lines):
        """Read the runs from the lines of a file, as bytes."""
        runs = []
        tool = 0
        length = 0.0
        position = 0.0
        isRelative = False
        isExtruderRelative = False
        for line in lines:
            # most lines are moves, and a file has millions of them: only what matters is
            # looked at any closer
            letter = line[:1]
            if letter == b"G":
                code = line.split(b";", 1)[0]
                command = code.split(None, 1)[0]
                if command in _MOVES:
                    match = _EXTRUSION.search(code)
                    if match is None:
                        continue
                    value = float(match.group(1))
                    if isRelative or isExtruderRelative:
                        length += value
                        position += value
                    else:
                        length += value - position
                        position = value
                elif command == b"G92":
                    match = _EXTRUSION.search(code)
                    if match is not None:
                        position = float(match.group(1))
                elif command == b"G90":
                    isRelative = False
                elif command == b"G91":
                    isRelative = True
            elif letter == b"M":
                if line.startswith(b"M82"):
                    isExtruderRelative = False
                elif line.startswith(b"M83"):
                    isExtruderRelative = True
            elif letter == b"T":
                match = _TOOL_CHANGE.match(line)
                if match is not None and int(match.group(1)) != tool:
                    runs.append((tool, length))
                    tool = int(match.group(1))
                    length = 0.0
                    position = 0.0
        runs.append((tool, length))
        return cls(runs)

    @property
    def total(self):
        """What the whole file extrudes, in mm."""
        return sum(length for _, length in self._runs)

    def lengthsUpTo(self, count):
        """
        Split `count` mm, extruded from the start of the file, onto the tools:
        {toolIndex: length}, without the tools that have extruded nothing by then.

        More than the file holds - a macro of the printer may extrude as well - is spread
        by the shares of the file.
        """
        if count <= 0.0:
            return {}
        lengths = {}
        left = count
        for tool, length in self._runs:
            lengths[tool] = lengths.get(tool, 0.0) + min(length, left)
            left -= length
            if left <= 0.0:
                break
        return splitByShares(count, lengths)


def splitByShares(count, shares):
    """Split `count` by {toolIndex: share}; tools without a share are left out."""
    shares = {tool: share for tool, share in shares.items() if share > 0.0}
    total = sum(shares.values())
    return {tool: count * share / total for tool, share in shares.items()}
