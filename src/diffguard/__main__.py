"""Allow running diffguard as python -m diffguard."""

import sys

from diffguard.cli import main

sys.exit(main())
