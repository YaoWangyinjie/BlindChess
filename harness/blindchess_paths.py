"""Data location for the public source checkout; no inference or file creation."""
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def dataset(version, *parts):
    return REPO.joinpath("datasets", version, *parts)
