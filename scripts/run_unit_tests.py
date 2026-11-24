"""Return a failing exit code when a full verification skips local evidence."""

import os
import sys
import unittest


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    missing_evidence = os.environ["COLLISIONS_FIXTURES_ONLY"] == "0" and bool(result.skipped)
    if missing_evidence:
        print("Full verification requires all local artifacts. See the project verification instructions.", file=sys.stderr)
    sys.exit(not result.wasSuccessful() or missing_evidence)
