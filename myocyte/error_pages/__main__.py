"""Run python -m error_pages OUTPUT_DIRECTORY from the application root."""

from argparse import ArgumentParser
from pathlib import Path

from . import PAGES, page

if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    output.mkdir(exist_ok=True, parents=True)
    for key in PAGES:
        (output / f"{key}.html").write_text(page(key), encoding="utf-8")
