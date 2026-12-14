"""python -m rcm.cli init     create the tables and index the policy library (safe to run again)"""

from __future__ import annotations

import sys

from rcm import db, kb


def main() -> None:
    if sys.argv[1:] != ["init"]:
        print(__doc__)
        sys.exit(2)
    conn = db.connect()
    db.migrate(conn)
    print("chunks indexed:", kb.index(conn))


if __name__ == "__main__":
    main()
