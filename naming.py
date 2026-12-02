import re
from dataclasses import dataclass
from pathlib import Path

PRECURSOR_RE = re.compile(r"^1_([a-z0-9]+(?:-[a-z0-9]+)*)\.ya?ml$")
BANKED_JSON_RE = re.compile(r"^3_([a-z0-9]+(?:-[a-z0-9]+)*)_(bs|ma)\.json$")


@dataclass(frozen=True)
class BankedArtifact:
    path: Path
    precursor_id: str
    dest: str  # "bs" | "ma"


def parse_banked_filename(path: Path) -> BankedArtifact:
    m = BANKED_JSON_RE.match(path.name)
    if not m:
        raise ValueError(
            f"Invalid banked filename '{path.name}': expected 3_<hyphenated-id>_(bs|ma).json"
        )
    return BankedArtifact(path=path, precursor_id=m.group(1), dest=m.group(2))