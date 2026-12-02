"""Fail if the measurement tables in README.md differ from `three-way-match report`."""
import sys
from pathlib import Path

readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
report = Path(sys.argv[1]).read_text()
start, end = "<!-- results:start -->\n", "<!-- results:end -->"
body = readme.split(start, 1)[1].split(end, 1)[0]
if body != report:
    sys.stderr.write("README tables are out of date; paste the output of `three-way-match report`\n")
    sys.exit(1)
